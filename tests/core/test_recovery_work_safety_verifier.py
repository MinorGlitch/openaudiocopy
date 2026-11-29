"""Independent checks of total work across subdivision and serialized resume."""

from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_subdivision import (
    AVAILABLE,
    DRIVE,
    LAYOUT,
    SETTINGS,
    SOURCE,
    SizeLimitedSession,
)
from core.test_subdivision_review import GroupedSizeLimit

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
)
from openaudiocopy.core.extraction.saved_audio import (
    ReadWork,
    SavedReadWork,
    UnresolvedRead,
)
from openaudiocopy.core.extraction.secure.alignment import Candidate
from openaudiocopy.core.extraction.secure.confirmed import ConfirmedAudio
from openaudiocopy.core.extraction.secure.overlap import PreviousOverlap
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.secure.work import RecoveryWork
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionPlan, make_plan
from openaudiocopy.outputs.saved_audio import SavedAudioStore


def span(first: int, count: int) -> SampleRange:
    return SampleRange(
        SampleFramePosition(first * 588), SampleFramePosition((first + count) * 588)
    )


def prepared(
    reader: SecureReader, wanted: SampleRange, cancel: CancellationToken | None = None
) -> None:
    with pytest.raises(SecureReadError):
        reader.prepare(wanted, cancel or CancellationToken(), progress=lambda _: None)


def store_for(tmp_path: Path) -> tuple[ExtractionPlan, SavedAudioStore]:
    plan = make_plan(DRIVE.info, LAYOUT, [1], {}, tmp_path)
    return plan, SavedAudioStore.create(plan, tmp_path)


@pytest.mark.parametrize("sectors", (1, 2, 8, 31))
@pytest.mark.parametrize("quality", (RecoveryQuality.LOW, RecoveryQuality.HIGH))
def test_full_traversal_cannot_multiply_owner_allowance(
    tmp_path: Path, sectors: int, quality: RecoveryQuality
) -> None:
    _, store = store_for(tmp_path)
    session = SizeLimitedSession(maximum=0)
    wanted = span(20, sectors)
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, quality=quality),
        saved=store.reading(ReadPass.COPY, 1),
        block_sectors=SectorCount(sectors),
    )
    prepared(reader, wanted)

    assert len(session.requests) == quality.attempts
    assert reader.report.attempts == len(session.requests)
    assert store.reading(ReadPass.COPY, 1).read_work() == (
        ReadWork(wanted, quality.attempts),
    )
    assert not store.reading(ReadPass.COPY, 1).accepted_ranges(
        wanted, CancellationToken()
    )


@pytest.mark.parametrize("after", (1, 3, 7, 15))
@pytest.mark.parametrize("cancel_at_dispatch", (False, True))
def test_cancel_reopen_keeps_shared_work(
    tmp_path: Path, after: int, cancel_at_dispatch: bool
) -> None:
    plan, store = store_for(tmp_path)
    wanted = span(20, 8)
    session = SizeLimitedSession(maximum=0)
    token = CancellationToken()
    if cancel_at_dispatch:
        session.before = lambda count, _: token.cancel() if count == after else None

    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=store.reading(ReadPass.COPY, 1),
        progress=lambda _: token.cancel() if len(session.requests) == after else None,
    )
    with pytest.raises(JobCancelled):
        reader.prepare(wanted, token, progress=lambda _: None)
    snapshot = store.snapshot()
    assert snapshot.work[0].work.attempts == len(session.requests) == after

    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    resumed_session = SizeLimitedSession(maximum=0)
    resumed = SecureReader(
        resumed_session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=reopened.reading(ReadPass.COPY, 1),
    )
    prepared(resumed, wanted)
    assert len(session.requests) + len(resumed_session.requests) == 16
    assert reopened.reading(ReadPass.COPY, 1).read_work() == (ReadWork(wanted, 16),)

    # Further resume reassesses originals but cannot replenish exhausted work.
    exhausted_session = SizeLimitedSession(maximum=0)
    exhausted = SecureReader(
        exhausted_session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=reopened.reading(ReadPass.COPY, 1),
    )
    prepared(exhausted, wanted)
    assert not exhausted_session.requests


def test_quality_increase_grants_only_remaining_delta(tmp_path: Path) -> None:
    plan, store = store_for(tmp_path)
    wanted = span(20, 8)
    first_session = SizeLimitedSession(maximum=0)
    first = SecureReader(
        first_session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=store.reading(ReadPass.COPY, 1),
    )
    prepared(first, wanted)

    reopened = SavedAudioStore.reopen(store.snapshot(), plan, CancellationToken())
    second_session = SizeLimitedSession(maximum=0)
    second = SecureReader(
        second_session,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, quality=RecoveryQuality.MEDIUM),
        saved=reopened.reading(ReadPass.COPY, 1),
    )
    prepared(second, wanted)
    assert len(first_session.requests) == len(second_session.requests) == 16
    assert reopened.reading(ReadPass.COPY, 1).read_work() == (ReadWork(wanted, 32),)


@pytest.mark.parametrize("other", (span(19, 3), span(21, 8), span(19, 10)))
def test_overlapping_request_cannot_create_new_owner(other: SampleRange) -> None:
    work = RecoveryWork((ReadWork(span(20, 8), 16),))
    with pytest.raises(ValueError, match="overlap"):
        work.owner(other)
    assert work.spent == 16


def test_sparse_holes_share_by_distinct_sectors_that_need_a_command() -> None:
    owner = span(20, 3)
    work = RecoveryWork((ReadWork(owner, 16),))
    child = span(20, 1)
    holes = (
        SampleRange(child.start, SampleFramePosition(child.start + 1)),
        SampleRange(SampleFramePosition(child.end - 1), child.end),
        span(22, 1),
    )
    assert work.allowance(child, 32, holes) == 8
    assert work.allowance(span(21, 1), 32, holes) == 0
    assert work.allowance(span(22, 1), 32, holes) == 8


def test_shared_exhaustion_overrides_minimum_child_turn() -> None:
    owner = span(20, 8)
    work = RecoveryWork((ReadWork(owner, 15),))
    children = tuple(span(20 + index, 1) for index in range(8))
    assert work.allowance(children[0], 16, children) == 1
    work.charge(children[0], 16, CancellationToken())
    for child in children[1:]:
        assert work.allowance(child, 16, children) == 0
        with pytest.raises(ValueError, match="exhausted"):
            work.charge(child, 16, CancellationToken())
    assert work.spent == 16


def test_storage_preserves_pass_separation_and_monotonic_work(tmp_path: Path) -> None:
    _, store = store_for(tmp_path)
    wanted = span(20, 8)
    copy = store.reading(ReadPass.COPY, 1)
    test = store.reading(ReadPass.TEST, 1)
    copy.save_work(ReadWork(wanted, 16), CancellationToken())
    test.save_work(ReadWork(wanted, 1), CancellationToken())
    assert copy.read_work() == (ReadWork(wanted, 16),)
    assert test.read_work() == (ReadWork(wanted, 1),)
    with pytest.raises(ValueError, match="refunded"):
        copy.save_work(ReadWork(wanted, 15), CancellationToken())
    with pytest.raises(ValueError, match="overlap"):
        copy.save_work(ReadWork(span(21, 1), 1), CancellationToken())


def test_failed_publication_never_dispatches_or_refunds_work() -> None:
    saved = []

    def fail(record: ReadWork, cancel: CancellationToken) -> None:
        saved.append(record)
        raise OSError("publication failed")

    work = RecoveryWork(save=fail)
    with pytest.raises(OSError, match="publication failed"):
        work.charge(span(20, 8), 16, CancellationToken())
    assert saved == [ReadWork(span(20, 8), 1)]
    assert work.spent == 1


@pytest.mark.parametrize("after", (4, 9, 16))
def test_exhaustion_and_resume_retain_every_usable_original(
    tmp_path: Path, after: int
) -> None:
    class DistinctResponses(SizeLimitedSession):
        def __init__(self, serial: int) -> None:
            super().__init__()
            self.serial = serial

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
            self.serial += 1
            return replace(
                block,
                pcm=block.pcm[:-4] + self.serial.to_bytes(4, "little"),
                c2_masks=bytes([1]) * (len(block.pcm) // 4),
            )

    plan, store = store_for(tmp_path)
    wanted = span(20, 8)
    session = DistinctResponses(0)
    token = CancellationToken()
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, use_c2=True),
        saved=store.reading(ReadPass.COPY, 1),
        progress=lambda _: token.cancel() if len(session.requests) == after else None,
    )
    with pytest.raises(JobCancelled):
        reader.prepare(wanted, token, progress=lambda _: None)
    snapshot = store.snapshot()
    original_offsets = {
        original.offset
        for attempt in snapshot.attempts
        for original in attempt.observations
    }
    assert len(original_offsets) == sum(count <= 3 for _, count in session.requests)

    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    second = DistinctResponses(session.serial)
    reader = SecureReader(
        second,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, use_c2=True),
        saved=reopened.reading(ReadPass.COPY, 1),
    )
    prepared(reader, wanted)
    originals = {
        original.offset
        for attempt in reopened.snapshot().attempts
        for original in attempt.observations
    }
    assert original_offsets <= originals
    assert len(originals) == sum(
        count <= 3 for _, count in (*session.requests, *second.requests)
    )
    assert len(session.requests) + len(second.requests) == 16


@pytest.mark.parametrize("after", (1, 4, 7, 9))
def test_grouped_dispatch_and_replay_charge_exactly_once(
    tmp_path: Path, after: int
) -> None:
    plan, store = store_for(tmp_path)
    wanted = span(20, 32)
    session = GroupedSizeLimit(cancel_after=after)
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=store.reading(ReadPass.COPY, 1),
        block_sectors=SectorCount(4),
    )
    with pytest.raises(JobCancelled):
        reader.prepare(wanted, CancellationToken(), progress=lambda _: None)
    snapshot = store.snapshot()
    assert session.groups
    assert sum(item.work.attempts for item in snapshot.work) == len(session.requests)

    reopened = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    second = GroupedSizeLimit(resumed=True)
    reader = SecureReader(
        second,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=reopened.reading(ReadPass.COPY, 1),
        block_sectors=SectorCount(4),
    )
    with suppress(SecureReadError):
        reader.prepare(wanted, CancellationToken(), progress=lambda _: None)
    records = reopened.snapshot().work
    assert sum(item.work.attempts for item in records) == (
        len(session.requests) + len(second.requests)
    )
    assert all(item.work.attempts <= 16 for item in records)
    assert all(item.work.source.frames == 4 * 588 for item in records)


def test_grouped_subrequests_share_an_existing_owner(tmp_path: Path) -> None:
    _, store = store_for(tmp_path)
    wanted = span(20, 32)
    saved = store.reading(ReadPass.COPY, 1)
    saved.save_work(ReadWork(wanted, 12), CancellationToken())
    session = GroupedSizeLimit()
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=saved,
        block_sectors=SectorCount(4),
    )
    prepared(reader, wanted)
    assert len(session.requests) <= 4
    assert saved.read_work() == (ReadWork(wanted, 12 + len(session.requests)),)


def test_missing_saved_owner_cannot_replenish_exhausted_history(tmp_path: Path) -> None:
    plan, store = store_for(tmp_path)
    wanted = span(20, 8)
    session = SizeLimitedSession(maximum=0)
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=store.reading(ReadPass.COPY, 1),
    )
    prepared(reader, wanted)
    snapshot = store.snapshot()
    assert snapshot.attempts
    with pytest.raises(ValueError):
        SavedAudioStore.reopen(replace(snapshot, work=()), plan, CancellationToken())


def test_overlapping_persisted_owners_reject_before_reader_creation(
    tmp_path: Path,
) -> None:
    plan, store = store_for(tmp_path)
    snapshot = replace(
        store.snapshot(),
        work=(
            SavedReadWork(ReadPass.COPY, 1, ReadWork(span(20, 8), 1)),
            SavedReadWork(ReadPass.COPY, 1, ReadWork(span(21, 8), 1)),
        ),
    )
    with pytest.raises(ValueError, match="overlap"):
        SavedAudioStore.reopen(snapshot, plan, CancellationToken())


def test_slow_failed_acquisitions_leave_remaining_owner_allowance(
    tmp_path: Path,
) -> None:
    plan, store = store_for(tmp_path)
    wanted = span(20, 8)
    settings = replace(SETTINGS, quality=RecoveryQuality.MEDIUM)
    saved = store.reading(ReadPass.COPY, 1)
    session = SizeLimitedSession(maximum=0)

    def alternate_failure(count: int, _: CancellationToken) -> None:
        session.error = (
            DeviceErrorCode.TIMEOUT if count % 2 else DeviceErrorCode.READ_FAILED
        )

    session.before = alternate_failure
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        settings,
        saved=saved,
        clock=lambda: 6.0 * len(session.requests),
    )
    with pytest.raises(DeviceError) as stalled:
        reader.prepare(wanted, CancellationToken(), progress=lambda _: None)
    assert stalled.value.code == DeviceErrorCode.STALLED
    assert len(session.requests) == reader.report.read_errors == 16
    assert reader.report.independent_reads == 0
    assert saved.read_work() == (ReadWork(wanted, 16),)

    reopened = SavedAudioStore.reopen(store.snapshot(), plan, CancellationToken())
    resumed = reopened.reading(ReadPass.COPY, 1)
    second = SizeLimitedSession(maximum=0)
    prepared(
        SecureReader(second, DRIVE.info, AVAILABLE, settings, saved=resumed), wanted
    )
    assert len(second.requests) == settings.quality.attempts - len(session.requests)
    assert resumed.read_work() == (ReadWork(wanted, settings.quality.attempts),)
    assert not resumed.accepted_ranges(wanted, CancellationToken())


def test_exhausted_region_does_not_prevent_later_clean_capture(tmp_path: Path) -> None:
    class DamagedRegion(SizeLimitedSession):
        def read(
            self,
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            self.maximum = 0 if start < 28 and start + count > 20 else 64
            return super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)

    _, store = store_for(tmp_path)
    session = DamagedRegion()
    saved = store.reading(ReadPass.COPY, 1)
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=saved,
        block_sectors=SectorCount(8),
    )
    prepared(reader, span(20, 32))
    assert saved.accepted(SectorAddress(44), SectorCount(8), CancellationToken()) == (
        SOURCE.read(SampleFramePosition(44 * 588), SampleFrameCount(8 * 588))
    )
    work = saved.read_work()
    assert len(work) == 4
    assert all(record.attempts <= 16 for record in work)
    assert sum(record.attempts for record in work) == len(session.requests)


@pytest.mark.parametrize("spent", (16, 63, 64))
@pytest.mark.parametrize("marked", (False, True))
def test_owner_exhaustion_finishes_conflicting_round_without_bypassing_c2(
    spent: int, marked: bool
) -> None:
    child = span(20, 1)
    expected = SOURCE.read(child.start, SampleFrameCount(child.frames))
    wrong = bytearray(expected)
    wrong[400] ^= 0x27
    flags = bytearray(child.frames)
    if marked:
        flags[100] = 1
    originals = [
        ReadBlock(
            LAYOUT.media_id,
            SectorAddress(20),
            expected if index < 13 else bytes(wrong),
            acquisition_id=index + 1,
            fresh=True,
            c2_masks=bytes(flags),
        )
        for index in range(20)
    ]
    session = SizeLimitedSession()
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        replace(SETTINGS, quality=RecoveryQuality.HIGH, use_c2=True),
    )
    reader._work = RecoveryWork((ReadWork(span(20, 8), spent),))
    if spent == 16:
        reader._attempt_limit = 16
    reader._pending_read = UnresolvedRead(
        source=child,
        attempts=len(originals),
        observations=tuple(originals),
        unresolved=(child,),
        recovering=True,
    )
    _, agreement = reader._assess_block(
        ConfirmedAudio(child),
        originals,
        [Candidate(block.pcm, block.c2_masks) for block in originals],
        None,
        CancellationToken(),
    )
    if spent == 64 and not marked:
        assert agreement.pcm == expected
    else:
        assert agreement.pcm is None
    assert not session.requests
    assert reader._work.spent == spent


def test_same_owner_group_members_can_share_one_fresh_acquisition_id(
    tmp_path: Path,
) -> None:
    class SharedGroupIds(SizeLimitedSession):
        group_read_limit = 8
        groups = 0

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
                original = self.read(
                    request.start,
                    request.count,
                    cancel,
                    bypass_cache=bypass_cache,
                    c2=c2,
                )
                received(index, replace(original, acquisition_id=self.groups))

    _, store = store_for(tmp_path)
    wanted = span(20, 32)
    saved = store.reading(ReadPass.COPY, 1)
    saved.save_work(ReadWork(wanted, 0), CancellationToken())
    session = SharedGroupIds(maximum=64)
    reader = SecureReader(
        session,
        DRIVE.info,
        AVAILABLE,
        SETTINGS,
        saved=saved,
        block_sectors=SectorCount(4),
    )
    reader.prepare(wanted, CancellationToken(), progress=lambda _: None)
    assert saved.accepted(SectorAddress(20), SectorCount(32), CancellationToken()) == (
        SOURCE.read(wanted.start, SampleFrameCount(wanted.frames))
    )
    assert session.groups == 2
    assert len(session.requests) == reader.report.independent_reads == 16
    assert reader.report.nonfresh_reads == 0
    assert saved.read_work() == (ReadWork(wanted, 16),)


@pytest.mark.parametrize("persisted", (False, True))
def test_borrowed_overlap_ids_survive_predecessor_context_removal(
    tmp_path: Path, persisted: bool
) -> None:
    _, store = store_for(tmp_path)
    previous = span(10, 1)
    pcm = SOURCE.read(previous.start, SampleFrameCount(previous.frames))
    originals = tuple(
        ReadBlock(LAYOUT.media_id, SectorAddress(10), pcm, number, True)
        for number in (1, 2)
    )
    saved = store.reading(ReadPass.COPY, 1) if persisted else None
    if saved is not None:
        saved.save_work(ReadWork(previous, 2), CancellationToken())
    session = SizeLimitedSession()
    reader = SecureReader(session, DRIVE.info, AVAILABLE, SETTINGS, saved=saved)
    live_reference = reader._seen_reads(previous)
    live_reference.update((1, 2))
    overlap = PreviousOverlap.completed(
        UnresolvedRead(previous, 2, originals, (), recovering=False),
        pcm,
        frozenset((1, 2)),
        frames=588,
    )
    reader._previous_overlap = overlap
    request = ReadRequest(SectorAddress(9), SectorCount(3))
    borrowed = None
    for number in (7, 8):
        borrowed = ReadBlock(
            LAYOUT.media_id,
            request.start,
            SOURCE.read(SampleFramePosition(9 * 588), SampleFrameCount(3 * 588)),
            number,
            True,
        )
        overlap.started(request)
        overlap.received(borrowed)
    reader._save_previous()
    reader._previous_overlap = None

    # A loop holding this set must see borrowed originals even after the active
    # predecessor context is replaced or invalidated. Saved remapped IDs alone
    # cannot provide this live-session protection.
    assert reader._seen_reads(previous) is live_reference
    assert live_reference == {1, 2, 7, 8}
    assert borrowed is not None
    assert (
        reader._validate_acquisition(
            borrowed, request.start, request.count, live_reference, CancellationToken()
        )
        is None
    )
    assert reader.report.nonfresh_reads == 1
    assert not session.requests
