"""An interrupted parent comparison must precede reuse of its accepted child."""

import random
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.recovery.candidates import CandidateReader
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
    ReadSession,
)
from openaudiocopy.core.extraction.saved_audio import SavedAudio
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
from openaudiocopy.core.planning.plan import ExtractionPlan, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec

PCM = random.Random(921798).randbytes(12 * 2352)
LAYOUT = DiscLayout(
    "pending-confirmation-review",
    (DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
    SectorAddress(12),
)
DRIVE = VirtualDrive(LAYOUT, MemoryPcm(PCM))
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588))
SOURCE = SampleRange(SampleFramePosition(4 * 588), SampleFramePosition(6 * 588))
SETTINGS = SecureSettings(quality=RecoveryQuality.MEDIUM, align_reads=False)


class ChangingParent:
    def __init__(self, native: ReadSession) -> None:
        self.native, self.layout = native, native.layout
        self.calls = 0

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.calls += 1
        block = self.native.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        data = bytearray(block.pcm)
        # The first sector is fully confirmed at16, including one wrong9/16
        # majority. At32 that frame ties, while the second sector's hole resolves.
        for frame, damaged in (
            (700, self.calls <= 16 and self.calls % 2 == 1),
            (300, self.calls <= 9 or 17 <= self.calls <= 23),
        ):
            if damaged:
                offset = (SOURCE.start + frame - start * 588) * 4
                data[offset : offset + 4] = b"\x01\x02\x03\x04"
        return replace(block, pcm=bytes(data))


@pytest.fixture
def interrupted_parent(tmp_path: Path) -> tuple[SavedAudio, ExtractionPlan]:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    interrupted: list[SavedAudio] = []

    def publication() -> None:
        snapshot = store.snapshot()
        if not interrupted and any(
            item.attempts == 32 and item.check_after_reads == 32
            for item in snapshot.attempts
        ):
            interrupted.append(snapshot)
            raise JobCancelled()

    store.changed = publication
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingParent(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
            block_sectors=SectorCount(2),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(4), SectorCount(2), CancellationToken())
    assert session.calls == 32
    assert len(interrupted) == 1

    codec = RecordCodec(SavedAudio)
    snapshot = codec.decode(codec.encode(interrupted[0]), SavedAudio)
    return snapshot, plan


@pytest.mark.parametrize("candidate", (False, True))
def test_due_parent_check_precedes_accepted_child_reuse(
    interrupted_parent: tuple[SavedAudio, ExtractionPlan], candidate: bool
) -> None:
    snapshot, plan = interrupted_parent
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    saved = reopened.reading(ReadPass.COPY, 1)
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingParent(native)
        secure = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=saved,
            block_sectors=SectorCount(2),
        )
        if candidate:
            collector = CandidateReader(secure, saved, align=False)
            try:
                collector.read(SectorAddress(4), SectorCount(1), CancellationToken())
            except DeviceError as error:
                assert error.code == DeviceErrorCode.UNRESOLVED
            else:
                assert any(
                    span.start <= SOURCE.start + 300 < span.end
                    for span in collector.uncertain
                )
        else:
            with pytest.raises(DeviceError) as error:
                secure.read(SectorAddress(4), SectorCount(1), CancellationToken())
            assert error.value.code == DeviceErrorCode.UNRESOLVED

    # The original parent has exhausted Medium. A child cannot get a new quota.
    assert session.calls == 0
    portions = saved.accepted_portions(SOURCE, CancellationToken())
    assert not any(
        part.start <= SOURCE.start + 300 < part.start + part.frames for part in portions
    )
    assert all(item.attempts == 32 for item in reopened.snapshot().attempts)


@pytest.mark.parametrize("stage", ("before", "after", "partition"))
def test_interrupted_parent_preflight_keeps_quota_and_withdrawal(
    interrupted_parent: tuple[SavedAudio, ExtractionPlan], stage: str
) -> None:
    snapshot, plan = interrupted_parent
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    saved = reopened.reading(ReadPass.COPY, 1)
    interrupted: list[SavedAudio] = []

    def publication() -> None:
        current = reopened.snapshot()
        if interrupted:
            return
        parts = saved.accepted_portions(SOURCE, CancellationToken())
        old_frame = any(
            part.start <= SOURCE.start + 300 < part.start + part.frames
            for part in parts
        )
        if stage == "partition":
            matches = len(current.attempts) == 2
        else:
            matches = len(current.attempts) == 1 and old_frame == (stage == "before")
        if matches:
            interrupted.append(current)
            raise JobCancelled()

    reopened.changed = publication
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingParent(native)
        reader = SecureReader(session, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(4), SectorCount(1), CancellationToken())
    assert session.calls == 0
    assert len(interrupted) == 1

    codec = RecordCodec(SavedAudio)
    frozen = codec.decode(codec.encode(interrupted[0]), SavedAudio)
    assert all(item.attempts == 32 for item in frozen.attempts)
    assert all(
        item.observations == snapshot.attempts[0].observations
        for item in frozen.attempts
    )
    final = SavedAudioStore.reopen(frozen, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingParent(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=final.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(DeviceError) as failure:
            reader.read(SectorAddress(4), SectorCount(1), CancellationToken())
    assert failure.value.code == DeviceErrorCode.UNRESOLVED
    assert session.calls == 0
    assert (
        final.reading(ReadPass.COPY, 1).accepted(
            SectorAddress(4), SectorCount(1), CancellationToken()
        )
        is None
    )


class GroupedParent(ChangingParent):
    group_read_limit = 8

    def read_group(
        self,
        requests: tuple[ReadRequest, ...],
        cancel: CancellationToken,
        *,
        before_read: Callable[[int], None],
        received: Callable[[int, ReadBlock], None],
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> None:
        for index, request in enumerate(requests):
            before_read(index)
            block = self.read(
                request.start,
                request.count,
                cancel,
                bypass_cache=bypass_cache,
                c2=c2,
            )
            received(index, block)


def test_grouped_prefetch_cannot_restart_an_exhausted_parent_child(
    interrupted_parent: tuple[SavedAudio, ExtractionPlan],
) -> None:
    snapshot, plan = interrupted_parent
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = GroupedParent(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=reopened.reading(ReadPass.COPY, 1),
            block_sectors=SectorCount(1),
        )
        with pytest.raises(DeviceError) as failure:
            reader.read(SectorAddress(4), SectorCount(2), CancellationToken())
    assert failure.value.code == DeviceErrorCode.UNRESOLVED
    assert session.calls == 0
    assert all(item.attempts == 32 for item in reopened.snapshot().attempts)


def test_currently_confirmed_sibling_reuses_audio_without_new_reads(
    interrupted_parent: tuple[SavedAudio, ExtractionPlan],
) -> None:
    snapshot, plan = interrupted_parent
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with DRIVE.open(LAYOUT.media_id) as native:
        session = ChangingParent(native)
        reader = SecureReader(
            session,
            DRIVE.info,
            AVAILABLE,
            SETTINGS,
            saved=reopened.reading(ReadPass.COPY, 1),
        )
        block = reader.read(SectorAddress(5), SectorCount(1), CancellationToken())
    assert block.pcm == PCM[5 * 2352 : 6 * 2352]
    assert session.calls == 0
