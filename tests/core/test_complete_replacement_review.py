"""A current complete check supersedes only its internal partial PCM cache."""

import random
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.saved_audio import SavedAudio, SavedReadStatus
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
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
    "complete-replacement-review",
    (DiscTrack(1, SectorAddress(0), SectorAddress(20)),),
    SectorAddress(20),
)
PCM = random.Random(828912).randbytes(20 * 2352)
DRIVE = VirtualDrive(LAYOUT, MemoryPcm(PCM))
SOURCE = SampleRange(SampleFramePosition(8 * 588), SampleFramePosition(9 * 588))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(20 * 588))
EXPECTED = PCM[8 * 2352 : 9 * 2352]


class ChangingMajority:
    def __init__(
        self,
        native: ReadSession,
        limit: int,
        *,
        slip: bool,
        calls: int = 0,
    ) -> None:
        self.native = native
        self.layout = native.layout
        self.limit = limit
        self.slip = slip
        self.calls = calls
        self.blocks: list[ReadBlock] = []

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = self.native.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        self.calls += 1
        data = bytearray(block.pcm)
        if self.calls <= self.limit // 2 - 1:
            first = (SOURCE.start + 100 - start * 588) * 4
            data[first : first + 4] = b"\x01\x02\x03\x04"
        if self.calls <= self.limit - 16 and self.calls % 2 == 0:
            first = (SOURCE.start + 300 - start * 588) * 4
            data[first : first + 4] = b"\x05\x06\x07\x08"
        if self.slip and self.calls == 1:
            data = data[:100] + data[102:] + bytes(2)
        block = replace(block, pcm=bytes(data))
        self.blocks.append(block)
        return block


@pytest.mark.parametrize("quality", (RecoveryQuality.MEDIUM, RecoveryQuality.HIGH))
@pytest.mark.parametrize("persist", (False, True))
@pytest.mark.parametrize("slip", (False, True))
def test_current_complete_check_replaces_partial_values_and_sources(
    tmp_path: Path,
    quality: RecoveryQuality,
    persist: bool,
    slip: bool,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path) if persist else None
    saved = store.reading(ReadPass.COPY, 1) if store is not None else None
    if saved is not None:
        saved.save(SectorAddress(2), PCM[2 * 2352 : 3 * 2352], CancellationToken())
        saved.save(
            SectorAddress(8),
            bytes(2352),
            CancellationToken(),
            unresolved=(SOURCE,),
        )
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingMajority(native, quality.attempts, slip=slip)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SecureSettings(quality=quality, align_reads=False),
            saved=saved,
        )
        result = reader.read(SectorAddress(8), SectorCount(1), CancellationToken())

    assert result.pcm == EXPECTED
    assert reader.report.attempts == session.calls == quality.attempts
    assert reader.report.independent_reads == quality.attempts
    assert reader.report.baseline_sectors == 6
    assert reader.report.requested_sectors == quality.attempts * 3
    assert not result.fresh and result.acquisition_id is None
    if saved is not None:
        assert (
            saved.accepted(SectorAddress(2), SectorCount(1), CancellationToken())
            == (PCM[2 * 2352 : 3 * 2352])
        )
        assert saved.accepted(
            SectorAddress(8), SectorCount(1), CancellationToken()
        ) == (EXPECTED)
        assert store is not None and not store.snapshot().attempts
        current = [block for block in store.snapshot().blocks if block.source == SOURCE]
        assert len(current) == 1 and current[0].status == SavedReadStatus.ACCEPTED
        settled = store.snapshot()
        with pytest.raises(ValueError, match="pending whole range"):
            saved.replace_complete(SOURCE, bytes(2352), CancellationToken())
        assert store.snapshot() == settled

    spans = reader.report.reconstructed_spans
    if slip:
        assert sum(span.source.frames for span in spans) == 588
        assert reader.report.reconstructed_frames == 588
        for span in spans:
            expected = PCM[span.source.start * 4 : span.source.end * 4]
            assert span.observations
            for location in span.observations:
                raw = session.blocks[location.acquisition_id - 1]
                assert location.read_start == raw.start
                first = location.word_offset * 2
                assert raw.pcm[first : first + span.source.frames * 4] == expected
        changed_frame = next(
            span
            for span in spans
            if span.source.start <= SOURCE.start + 100 < span.source.end
        )
        assert len(changed_frame.observations) == quality.attempts // 2 + 1
    else:
        assert not spans and reader.report.reconstructed_frames == 0


@pytest.mark.parametrize("after_publication", (False, True))
def test_interrupted_complete_publication_resumes_without_another_read(
    tmp_path: Path,
    after_publication: bool,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    saved = store.reading(ReadPass.COPY, 1)
    saved.save(SectorAddress(2), PCM[2 * 2352 : 3 * 2352], CancellationToken())
    interrupted: list[SavedAudio] = []

    def publication() -> None:
        snapshot = store.snapshot()
        if interrupted:
            return
        complete = any(
            block.status == SavedReadStatus.ACCEPTED and block.source == SOURCE
            for block in snapshot.blocks
        )
        if complete != after_publication:
            return
        if not complete and not any(item.attempts == 64 for item in snapshot.attempts):
            return
        interrupted.append(snapshot)
        raise JobCancelled()

    store.changed = publication
    settings = SecureSettings(quality=RecoveryQuality.HIGH, align_reads=False)
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingMajority(native, 64, slip=True)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            settings,
            saved=saved,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(8), SectorCount(1), CancellationToken())
    assert session.calls == 64
    assert len(interrupted) == 1

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(interrupted[0]), SavedAudio)
    if after_publication:
        assert not snapshot.attempts
    else:
        assert snapshot.attempts[0].attempts == 64
        assert snapshot.attempts[0].check_after_reads == 64
        assert len(snapshot.attempts[0].observations) == 64
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingMajority(native, 64, slip=True, calls=64)
        retry = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            settings,
            saved=reopened.reading(ReadPass.COPY, 1),
        )
        result = retry.read(SectorAddress(8), SectorCount(1), CancellationToken())
    assert result.pcm == EXPECTED
    assert session.calls == 64 and not session.blocks
    assert retry.report.attempts == 0
    assert (
        reopened.reading(ReadPass.COPY, 1).accepted(
            SectorAddress(2), SectorCount(1), CancellationToken()
        )
        == PCM[2 * 2352 : 3 * 2352]
    )
