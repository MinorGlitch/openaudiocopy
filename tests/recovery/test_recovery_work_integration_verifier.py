"""Independent integration checks for shared acquisition work and durable Resume."""

from collections.abc import Callable
from pathlib import Path

import pytest
from recovery.jobs import resume_job, start_job

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    CachePreparationError,
    DeviceError,
    DeviceErrorCode,
    ReadBlock,
    ReadRequest,
    ReadSession,
)
from openaudiocopy.core.extraction.saved_audio import (
    ReadWork,
    SavedAudio,
    UnresolvedRead,
)
from openaudiocopy.core.extraction.secure.alignment import Candidate
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.extraction.secure.confirmed import ConfirmedAudio
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.extraction.secure.work import RecoveryWork
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.virtual import (
    FaultKind,
    GeneratedPcm,
    ReadFault,
    VirtualDrive,
)
from openaudiocopy.outputs.saved_audio import SavedAudioStore
from openaudiocopy.persistence.records import RecordCodec


def virtual_drive(sectors: int = 8) -> VirtualDrive:
    layout = DiscLayout(
        "work-verifier",
        (DiscTrack(1, SectorAddress(0), SectorAddress(sectors)),),
        SectorAddress(sectors),
    )
    return VirtualDrive(layout, GeneratedPcm())


def available(drive: VirtualDrive) -> SampleRange:
    return SampleRange(
        SampleFramePosition(0), SampleFramePosition(drive.layout.lead_out * 588)
    )


class FailedPrefix:
    def __init__(self, source: ReadSession, end: int, *, cache: bool = False) -> None:
        self.source = source
        self.end = end
        self.cache = cache
        self.requests: list[ReadRequest] = []

    @property
    def layout(self) -> DiscLayout:
        return self.source.layout

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        cancel.check()
        self.requests.append(ReadRequest(start, count))
        if start < self.end:
            failure = DeviceError(DeviceErrorCode.READ_FAILED, "Unreadable prefix")
            if self.cache:
                raise CachePreparationError(failure, SectorAddress(500), SectorCount(8))
            raise failure
        return self.source.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)


class GroupedPrefix(FailedPrefix):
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


def roundtrip(store: SavedAudioStore) -> SavedAudioStore:
    codec = RecordCodec(SavedAudio)
    return SavedAudioStore(codec.decode(codec.encode(store.snapshot()), SavedAudio))


@pytest.mark.parametrize("cache", [False, True])
def test_full_prepare_resume_and_quality_increase_share_one_allowance(
    tmp_path: Path, cache: bool
) -> None:
    drive = virtual_drive(160)
    target = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(18 * 588))
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    requests = []
    for quality, expected in (
        (RecoveryQuality.LOW, 16),
        (RecoveryQuality.LOW, 0),
        (RecoveryQuality.MEDIUM, 16),
    ):
        with drive.open(drive.layout.media_id) as native:
            session = FailedPrefix(native, 18, cache=cache)
            reader = SecureReader(
                session,
                drive.info,
                available(drive),
                SecureSettings(quality=quality, align_reads=False),
                saved=store.reading(ReadPass.COPY, 1),
            )
            with pytest.raises(SecureReadError):
                reader.prepare(target, CancellationToken(), lambda _: None)
            assert len(session.requests) == expected
            assert reader.report.independent_reads == 0
            requests.extend(session.requests)
        store = roundtrip(store)

    work = store.reading(ReadPass.COPY, 1).read_work()
    assert len(work) == 1 and work[0].attempts == 32
    assert work[0].source == target
    assert not store.snapshot().blocks
    assert bool(len({request.count for request in requests}) > 1) is not cache


def test_cancellation_after_durable_charge_does_not_refund_work(tmp_path: Path) -> None:
    drive = virtual_drive(160)
    target = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(18 * 588))
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()

    def checkpoint() -> None:
        if sum(record.work.attempts for record in store.snapshot().work) == 3:
            token.cancel()
            token.check()

    store.changed = checkpoint
    with drive.open(drive.layout.media_id) as native:
        session = FailedPrefix(native, 18)
        reader = SecureReader(
            session,
            drive.info,
            available(drive),
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.prepare(target, token, lambda _: None)
        assert len(session.requests) == 2

    reopened = roundtrip(store)
    with drive.open(drive.layout.media_id) as native:
        session = FailedPrefix(native, 18)
        reader = SecureReader(
            session,
            drive.info,
            available(drive),
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
            saved=reopened.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(target, CancellationToken(), lambda _: None)
        assert len(session.requests) == 13
    assert reopened.reading(ReadPass.COPY, 1).read_work()[0].attempts == 16


def test_failed_region_does_not_spend_later_healthy_region_allowance(
    tmp_path: Path,
) -> None:
    drive = virtual_drive(160)
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    with drive.open(drive.layout.media_id) as native:
        session = FailedPrefix(native, 62)
        reader = SecureReader(
            session,
            drive.info,
            available(drive),
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(SecureReadError):
            reader.prepare(available(drive), CancellationToken(), lambda _: None)
    assert any(
        block.source.end == available(drive).end for block in store.snapshot().blocks
    )
    work = store.reading(ReadPass.COPY, 1).read_work()
    assert work[0].attempts == 16
    assert len(work) >= 3 and all(record.attempts <= 16 for record in work)
    assert sum(record.attempts for record in work) == len(session.requests)


def test_ordinary_failed_job_resume_preserves_spent_allowance(tmp_path: Path) -> None:
    drive = virtual_drive()
    damaged = VirtualDrive(
        drive.layout,
        GeneratedPcm(),
        faults=tuple(ReadFault(call, FaultKind.READ_ERROR) for call in range(1, 1000)),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
        ),
    )
    failed = start_job(plan, damaged, CancellationToken())
    assert failed.phase == JobPhase.FAILED
    assert failed.saved_audio is not None
    assert all(record.work.attempts == 16 for record in failed.saved_audio.work)
    medium = resume_job(
        plan, drive, RecoveryQuality.MEDIUM, CancellationToken(), lambda _: None
    )
    assert medium.result.phase == JobPhase.FAILED
    assert medium.result.saved_audio is not None
    assert all(record.work.attempts <= 32 for record in medium.result.saved_audio.work)
    original_reads = tuple(
        observation
        for attempt in medium.result.saved_audio.attempts
        for observation in attempt.observations
    )
    assert original_reads
    resumed = resume_job(
        medium.plan, drive, RecoveryQuality.HIGH, CancellationToken(), lambda _: None
    ).result
    assert resumed.phase == JobPhase.COMPLETED, resumed.failure
    assert resumed.tracks[0].recovery.attempts > failed.tracks[0].recovery.attempts


def test_ordinary_test_copy_owns_separate_work(tmp_path: Path) -> None:
    drive = virtual_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    result = start_job(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert {record.kind for record in result.tracks[0].passes} == {
        ReadPass.TEST,
        ReadPass.COPY,
    }
    assert all(record.read_commands > 0 for record in result.tracks[0].passes)
    assert (
        result.tracks[0].passes[0].read_commands
        == result.tracks[0].passes[1].read_commands
    )


def test_failed_test_work_cannot_exhaust_copy_work(tmp_path: Path) -> None:
    drive = virtual_drive(160)
    target = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(18 * 588))
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    for kind in (ReadPass.TEST, ReadPass.COPY):
        with drive.open(drive.layout.media_id) as native:
            session = FailedPrefix(native, 18)
            reader = SecureReader(
                session,
                drive.info,
                available(drive),
                SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
                saved=store.reading(kind, 1),
            )
            with pytest.raises(SecureReadError):
                reader.prepare(target, CancellationToken(), lambda _: None)
            assert len(session.requests) == 16
        store = roundtrip(store)
    assert len(store.snapshot().work) == 2
    assert all(record.work.attempts == 16 for record in store.snapshot().work)


def test_closed_demo_unreadable_sector_uses_shared_work_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.UNREADABLE
    )
    drive = workspace.drive
    start = drive.layout.tracks[0].start + 86
    target = SampleRange(
        SampleFramePosition(start * 588), SampleFramePosition((start + 8) * 588)
    )
    extent = SampleRange(
        SampleFramePosition(0), SampleFramePosition(drive.layout.lead_out * 588)
    )
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    for expected_commands in (16, 0):
        with drive.open(drive.layout.media_id) as session:
            reader = SecureReader(
                session,
                drive.info,
                extent,
                SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
                saved=store.reading(ReadPass.COPY, 1),
            )
            with pytest.raises(SecureReadError):
                reader.prepare(target, CancellationToken(), lambda _: None)
            assert reader.report.attempts == expected_commands
            assert reader.report.unresolved_ranges
        store = roundtrip(store)
    assert store.reading(ReadPass.COPY, 1).read_work()[0].attempts == 16


@pytest.mark.parametrize("failure_end", [0, 18])
def test_grouped_collection_replay_charges_each_dispatch_once(
    tmp_path: Path, failure_end: int
) -> None:
    drive = virtual_drive(600)
    target = SampleRange(SampleFramePosition(10 * 588), SampleFramePosition(134 * 588))
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    with drive.open(drive.layout.media_id) as native:
        session = GroupedPrefix(native, failure_end)
        reader = SecureReader(
            session,
            drive.info,
            available(drive),
            SecureSettings(quality=RecoveryQuality.LOW, align_reads=False),
            saved=store.reading(ReadPass.COPY, 1),
        )
        if failure_end:
            with pytest.raises(SecureReadError):
                reader.prepare(target, CancellationToken(), lambda _: None)
        else:
            reader.prepare(target, CancellationToken(), lambda _: None)

    work = roundtrip(store).reading(ReadPass.COPY, 1).read_work()
    assert len(work) == 2
    assert sum(record.attempts for record in work) == len(session.requests)
    assert max(record.attempts for record in work) <= 16
    if not failure_end:
        assert len(session.requests) == 4


@pytest.mark.parametrize(
    ("quality", "count"),
    [(RecoveryQuality.MEDIUM, 17), (RecoveryQuality.EXTENDED, 65)],
)
def test_resume_first_traversal_cannot_accept_a_partial_conflicting_round(
    quality: RecoveryQuality, count: int
) -> None:
    drive = virtual_drive(160)
    target = SampleRange(SampleFramePosition(20 * 588), SampleFramePosition(21 * 588))
    expected = GeneratedPcm().read(target.start, SampleFrameCount(target.frames))
    changed = bytearray(expected)
    changed[400] ^= 0x37
    originals = [
        ReadBlock(
            drive.layout.media_id,
            SectorAddress(20),
            expected if index <= count // 2 else bytes(changed),
            acquisition_id=index + 1,
            fresh=True,
        )
        for index in range(count)
    ]
    candidates = [Candidate(block.pcm) for block in originals]
    token = CancellationToken()
    # The raw comparison finds a majority; the scheduler must still withhold it
    # because the current recovery round was interrupted before completion.
    raw = check_recovery(originals, candidates, target, None, token, align_reads=False)
    assert raw.agreement.pcm == expected
    assert raw.agreement.conflicting_ranges

    with drive.open(drive.layout.media_id) as native:
        session = FailedPrefix(native, 0)
        reader = SecureReader(
            session,
            drive.info,
            available(drive),
            SecureSettings(quality=quality, align_reads=False),
        )
        reader._attempt_limit = 16
        reader._work = RecoveryWork((ReadWork(target, count),))
        reader._pending_read = UnresolvedRead(
            source=target,
            attempts=count,
            observations=tuple(originals),
            unresolved=(target,),
            recovering=True,
        )
        _, result = reader._assess_block(
            ConfirmedAudio(target), originals, candidates, None, token
        )
        assert result.pcm is None
        assert not result.portions
        assert not session.requests
        assert reader._work.spent == count
