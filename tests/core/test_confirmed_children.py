"""Subdivision retains accepted audio, never nominal candidates or stale votes."""

import random
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import (
    RecoveryProgress,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec

LAYOUT = DiscLayout(
    "confirmed-children",
    (DiscTrack(1, SectorAddress(0), SectorAddress(30)),),
    SectorAddress(30),
)
PCM = random.Random(78102).randbytes(30 * 2352)
DRIVE = VirtualDrive(LAYOUT, MemoryPcm(PCM))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(30 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.HIGH, align_reads=False)


class DamagedFrame:
    def __init__(self, session: ReadSession) -> None:
        self.session = session
        self.layout = session.layout
        self.requests: list[tuple[int, int]] = []
        self.originals: dict[int, ReadBlock] = {}

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.requests.append((start, count))
        block = self.session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        attempt = len(self.requests)
        if attempt <= 16:
            data = bytearray(block.pcm)
            offset = (10 * 588 + 100 - start * 588) * 4
            data[offset : offset + 4] = attempt.to_bytes(4, "little")
            if attempt == 1:
                first = ((10 - start) * 1176 + 400) * 2
                last = ((10 - start) * 1176 + 600) * 2
                data = (
                    data[:first]
                    + data[first + 2 : last]
                    + data[last - 2 : last]
                    + data[last:]
                )
            block = replace(block, pcm=bytes(data))
        assert block.acquisition_id is not None
        self.originals[block.acquisition_id] = block
        return block


@pytest.mark.parametrize("persist", [False, True])
def test_parent_confirmed_children_do_not_spend_more_reads(
    tmp_path: Path, persist: bool
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path) if persist else None
    with DRIVE.open(LAYOUT.media_id) as native:
        session = DamagedFrame(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1) if store is not None else None,
        )
        result = reader.read(SectorAddress(10), SectorCount(5), CancellationToken())

    assert result.pcm == PCM[10 * 2352 : 15 * 2352]
    assert len(session.requests) == 48
    assert reader.report.attempts == 48
    assert reader.report.requested_sectors == sum(n for _, n in session.requests)
    assert all(count == 3 for _, count in session.requests[16:])
    assert not reader.report.unresolved_ranges
    for span in reader.report.reconstructed_spans:
        expected = PCM[span.source.start * 4 : span.source.end * 4]
        assert len(span.observations) >= 6
        for source in span.observations:
            original = session.originals[source.acquisition_id]
            start = source.word_offset * 2
            assert original.pcm[start : start + len(expected)] == expected
    if store is not None:
        assert not store.snapshot().attempts


@pytest.mark.parametrize("raise_on_cancel", [False, True])
def test_confirmed_children_survive_cancel_and_saved_record_roundtrip(
    tmp_path: Path, raise_on_cancel: bool
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()

    def on_progress(progress: RecoveryProgress) -> None:
        if progress.attempt == 16:
            cancel.cancel()
            if raise_on_cancel:
                cancel.check()

    with DRIVE.open(LAYOUT.media_id) as native:
        session = DamagedFrame(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            progress=on_progress,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(10), SectorCount(5), cancel)

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(store.snapshot()), SavedAudio)
    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    saved = resumed.reading(ReadPass.COPY, 1)
    assert (
        saved.accepted(SectorAddress(12), SectorCount(3), CancellationToken())
        == (PCM[12 * 2352 : 15 * 2352])
    )
    future = [item for item in snapshot.attempts if item.source.end > 12 * 588]
    assert len(future) == 1
    assert not future[0].unresolved
    assert future[0].check_after_reads is None
    assert len(future[0].observations) == future[0].attempts == 16

    with DRIVE.open(LAYOUT.media_id) as native:
        # A new session supplies clean reads; the original sixteen remain in
        # the saved quota and must still be outvoted at the damaged frame.
        retry = SecureReader(native, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
        result = retry.read(SectorAddress(10), SectorCount(5), CancellationToken())
    assert result.pcm == PCM[10 * 2352 : 15 * 2352]
    assert retry.report.attempts == 32
    assert not resumed.snapshot().attempts
