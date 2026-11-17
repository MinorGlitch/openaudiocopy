"""Independent grouped acquisition and saved-child retry checks."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from core import test_ordering_subdivision as ordering
from core.test_secure_subdivision import (
    AVAILABLE,
    DRIVE,
    LAYOUT,
    SETTINGS,
    SOURCE,
    SizeLimitedSession,
)

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.jobs.reading import AcquisitionSession
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import ReadObservation, RecoveryQuality
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore


class GroupedSizeLimit(SizeLimitedSession):
    group_read_limit = 8

    def __init__(self, cancel_after: int = 0, *, resumed: bool = False) -> None:
        super().__init__(maximum=6 if resumed else 64)
        self.cancel_after = cancel_after
        self.groups = 0

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        # The first sweep succeeds, then large requests become unreadable.
        if len(self.requests) == 8:
            self.maximum = 6
        if self.cancel_after and len(self.requests) + 1 == self.cancel_after:
            self.before = lambda _, token: token.cancel()
        return super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)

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
        self.groups += 1
        for index, request in enumerate(requests):
            before_read(index)
            received(
                index,
                self.read(
                    request.start,
                    request.count,
                    cancel,
                    bypass_cache=bypass_cache,
                    c2=c2,
                ),
            )


@pytest.mark.parametrize("checkpoint", (False, True))
@pytest.mark.parametrize("after", (10, 35, 90))
def test_resume_keeps_subdivided_ranges_and_later_group_observations(
    tmp_path: Path,
    checkpoint: bool,
    after: int,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    session = GroupedSizeLimit(after)
    events: list[ReadObservation] = []
    reader = SecureReader(
        AcquisitionSession(session),
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=store.reading(ReadPass.COPY, 1),
        observe=events.append,
        checkpoint=(lambda *_: None) if checkpoint else None,
        block_sectors=SectorCount(8),
    )

    with pytest.raises(JobCancelled):
        reader.read(SectorAddress(20), SectorCount(64), CancellationToken())

    assert session.groups == 2
    assert reader.report.attempts == len(session.requests) == after
    assert reader.report.requested_sectors == sum(n for _, n in session.requests)
    snapshot = store.snapshot()
    assert snapshot.attempts

    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    second = GroupedSizeLimit(resumed=True)
    retry = SecureReader(
        AcquisitionSession(second),
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=reopened.reading(ReadPass.COPY, 1),
        observe=events.append,
        block_sectors=SectorCount(8),
    )
    result = retry.read(SectorAddress(20), SectorCount(64), CancellationToken())

    assert result.pcm == SOURCE.read(
        SampleFramePosition(20 * 588), SampleFrameCount(64 * 588)
    )
    assert not reopened.snapshot().attempts
    assert retry.report.attempts == len(second.requests)
    assert retry.report.requested_sectors == sum(n for _, n in second.requests)
    assert reader.report.baseline_sectors + retry.report.baseline_sectors == 160
    assert all(event.attempt <= 16 for event in events)
    assert all(event.independent_reads >= 6 for event in events if event.accepted)


class RepeatedAcquisition(SizeLimitedSession):
    def __init__(self) -> None:
        super().__init__(maximum=64)

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        number = len(self.requests)
        if number == 3:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Large read failed")
        if number == 2:
            pcm = bytearray(block.pcm)
            pcm[(22 - start) * 588 * 4] ^= 0x55
            return replace(block, pcm=bytes(pcm))
        if number > 3:
            return replace(block, acquisition_id=1)
        return block


def test_live_parent_acquisition_ids_cannot_supply_more_child_votes(
    tmp_path: Path,
) -> None:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    session = RepeatedAcquisition()
    # Exercise the reader's inherited-ID protection without an outer session
    # wrapper rejecting reused IDs first.
    reader = SecureReader(
        session, DRIVE.info, AVAILABLE, SETTINGS, saved=store.reading(ReadPass.COPY, 1)
    )

    with pytest.raises(SecureReadError):
        reader.prepare(
            SampleRange(SampleFramePosition(20 * 588), SampleFramePosition(28 * 588)),
            CancellationToken(),
            progress=lambda _: None,
        )

    assert reader.report.attempts == len(session.requests) == 16
    assert reader.report.independent_reads == 2
    assert reader.report.nonfresh_reads == 13
    assert reader.report.unresolved_ranges


@pytest.mark.parametrize("quality", (RecoveryQuality.LOW, RecoveryQuality.MEDIUM))
def test_ordering_split_does_not_extend_the_remaining_attempt_budget(
    tmp_path: Path,
    quality: RecoveryQuality,
) -> None:
    plan = make_plan(ordering.DRIVE.info, ordering.LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    observations: list[ReadObservation] = []
    with ordering.DRIVE.open(ordering.LAYOUT.media_id) as native:
        session = ordering.DamagedPackets(native)
        reader = SecureReader(
            session,
            ordering.DRIVE.info,
            ordering.AVAILABLE,
            replace(ordering.SETTINGS, quality=quality),
            observe=observations.append,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(
                SampleRange(
                    SampleFramePosition(20 * 588), SampleFramePosition(28 * 588)
                ),
                CancellationToken(),
                progress=lambda _: None,
            )

    assert len(session.requests) == quality.attempts
    assert sum(item.work.attempts for item in store.snapshot().work) == quality.attempts
    assert not any(item.accepted for item in observations)
    if quality is RecoveryQuality.LOW:
        assert {count for _, count in session.requests} == {10}
    else:
        assert {count for _, count in session.requests} == {3, 10}
        assert all(item.independent_reads <= 32 for item in observations)


class ReusedOrderingReads(ordering.DamagedPackets):
    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
        if len(self.requests) > 16:
            return replace(block, acquisition_id=1)
        return block


def test_ordering_children_cannot_reuse_original_acquisition_ids(
    tmp_path: Path,
) -> None:
    plan = make_plan(ordering.DRIVE.info, ordering.LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    observations: list[ReadObservation] = []
    with ordering.DRIVE.open(ordering.LAYOUT.media_id) as native:
        session = ReusedOrderingReads(native)
        reader = SecureReader(
            session,
            ordering.DRIVE.info,
            ordering.AVAILABLE,
            ordering.SETTINGS,
            observe=observations.append,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(
                SampleRange(
                    SampleFramePosition(20 * 588), SampleFramePosition(28 * 588)
                ),
                CancellationToken(),
                progress=lambda _: None,
            )

    assert reader.report.read_errors == 0
    assert len(session.requests) == 64
    assert reader.report.independent_reads == 16
    assert reader.report.nonfresh_reads == 48
    assert {count for _, count in session.requests} == {3, 10}
    assert not any(item.accepted for item in observations)


class GroupedOrderingReads(ordering.DamagedPackets):
    group_read_limit = 2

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
            received(
                index,
                self.read(
                    request.start,
                    request.count,
                    cancel,
                    bypass_cache=bypass_cache,
                    c2=c2,
                ),
            )


def test_ordering_split_preserves_unprocessed_group_packets_on_resume(
    tmp_path: Path,
) -> None:
    plan = make_plan(ordering.DRIVE.info, ordering.LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()
    observations: list[ReadObservation] = []
    with ordering.DRIVE.open(ordering.LAYOUT.media_id) as native:
        session = GroupedOrderingReads(native, maximum=3)
        reader = SecureReader(
            session,
            ordering.DRIVE.info,
            ordering.AVAILABLE,
            ordering.SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
            progress=lambda item: cancel.cancel() if item.attempt == 17 else None,
            block_sectors=SectorCount(2),
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(20), SectorCount(4), cancel)

    snapshot = store.snapshot()
    assert sorted(item.attempts for item in snapshot.attempts) == [2, 16, 17]
    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with ordering.DRIVE.open(ordering.LAYOUT.media_id) as native:
        second = GroupedOrderingReads(native, maximum=3)
        retry = SecureReader(
            second,
            ordering.DRIVE.info,
            ordering.AVAILABLE,
            ordering.SETTINGS,
            saved=reopened.reading(ReadPass.COPY, 1),
            observe=observations.append,
            block_sectors=SectorCount(2),
        )
        result = retry.read(SectorAddress(20), SectorCount(4), CancellationToken())

    assert result.pcm == ordering.PCM[20 * 2352 : 24 * 2352]
    assert not reopened.snapshot().attempts
    assert reader.report.attempts + retry.report.attempts == len(
        session.requests
    ) + len(second.requests)
    assert reader.report.baseline_sectors + retry.report.baseline_sectors == 16
    assert all(item.attempt <= 64 for item in observations)
    assert all(item.independent_reads >= 6 for item in observations if item.accepted)


class RoundCompletionSession(ordering.DamagedPackets):
    fail_final = False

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
        if self.fail_final and len(self.requests) == 16:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Final request failed")

        block = self.session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if len(self.requests) == 2:
            pcm = bytearray(block.pcm)
            pcm[(21 - start) * 2352 + 80] ^= 3
            return replace(block, pcm=bytes(pcm))
        return block


@pytest.mark.parametrize("failed_final_request", (False, True))
@pytest.mark.parametrize("cancel_from_observer", (False, True))
def test_completed_reconstruction_is_saved_when_its_callbacks_cancel(
    tmp_path: Path,
    failed_final_request: bool,
    cancel_from_observer: bool,
) -> None:
    plan = make_plan(ordering.DRIVE.info, ordering.LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    cancel = CancellationToken()
    expected = ordering.PCM[20 * 2352 : 28 * 2352]

    def observe(item: ReadObservation) -> None:
        if cancel_from_observer and item.attempt == 16:
            assert item.accepted
            cancel.cancel()
            cancel.check()

    with ordering.DRIVE.open(ordering.LAYOUT.media_id) as native:
        session = RoundCompletionSession(native)
        session.fail_final = failed_final_request
        reader = SecureReader(
            session,
            ordering.DRIVE.info,
            ordering.AVAILABLE,
            ordering.SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
            progress=(
                None
                if cancel_from_observer
                else lambda item: cancel.cancel() if item.attempt == 16 else None
            ),
            observe=observe,
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(20), SectorCount(8), cancel)

    snapshot = store.snapshot()
    assert not snapshot.attempts
    assert (
        store.reading(ReadPass.COPY, 1).accepted(
            SectorAddress(20), SectorCount(8), CancellationToken()
        )
        == expected
    )

    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with ordering.DRIVE.open(ordering.LAYOUT.media_id) as native:
        second = RoundCompletionSession(native)
        retry = SecureReader(
            second,
            ordering.DRIVE.info,
            ordering.AVAILABLE,
            ordering.SETTINGS,
            saved=reopened.reading(ReadPass.COPY, 1),
        )
        result = retry.read(SectorAddress(20), SectorCount(8), CancellationToken())

    assert result.pcm == expected
    assert not second.requests
    assert retry.report.reused_frames == 8 * 588
