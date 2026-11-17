"""Independent sweeps preserve packet boundaries, cancellation and retry history."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    GroupReadSession,
    ReadBlock,
    ReadRequest,
    ReadSession,
)
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.jobs.control import TrackReadAborted
from openaudiocopy.core.jobs.model import PassResult, PassStatus
from openaudiocopy.core.jobs.reading import AcquisitionSession, DiscardAudio, read_pass
from openaudiocopy.core.jobs.scheduling import ReadingSchedule
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.read_policy import ReadPolicy
from openaudiocopy.core.models.recovery import ReadMode, ReadObservation, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.devices.virtual import (
    FaultKind,
    GeneratedPcm,
    ReadFault,
    VirtualDrive,
)
from openaudiocopy.outputs.saved_audio import SavedAudioStore

LAYOUT = DiscLayout(
    "grouped-audio",
    (DiscTrack(1, SectorAddress(0), SectorAddress(600)),),
    SectorAddress(600),
)
AVAILABLE = SampleRange(SampleFramePosition(0), SampleFramePosition(600 * 588))
SOURCE = GeneratedPcm()
START, COUNT = SectorAddress(10), SectorCount(496)
SETTINGS = SecureSettings(align_reads=False)


class ObservedSession:
    def __init__(self, source: ReadSession, *, cancel_after: int = 0) -> None:
        self.source = source
        self.cancel_after = cancel_after
        self.requests: list[ReadRequest] = []
        self.groups: list[tuple[ReadRequest, ...]] = []

    @property
    def layout(self) -> DiscLayout:
        return self.source.layout

    @property
    def group_read_limit(self) -> int:
        return 8

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.requests.append(ReadRequest(start, count))
        return self.source.read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)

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
        assert isinstance(self.source, GroupReadSession)
        self.groups.append(requests)

        def before(index: int) -> None:
            self.requests.append(requests[index])
            before_read(index)

        def receive(index: int, block: ReadBlock) -> None:
            received(index, block)
            if len(self.requests) == self.cancel_after:
                cancel.cancel()

        self.source.read_group(
            requests,
            cancel,
            before_read=before,
            received=receive,
            bypass_cache=bypass_cache,
            c2=c2,
        )


@pytest.mark.parametrize("maximum", [16, 25, 64])
@pytest.mark.parametrize("c2", [False, True])
def test_clean_sweeps_keep_small_packets_and_one_speed_update(
    maximum: int,
    c2: bool,
) -> None:
    drive = VirtualDrive(LAYOUT, SOURCE)
    payload = maximum - 2
    count = SectorCount(8 * payload)
    changes: list[ReadObservation] = []
    with drive.open(LAYOUT.media_id) as session:
        observed = ObservedSession(session)
        reader = SecureReader(
            AcquisitionSession(observed),
            replace(drive.info, max_read_sectors=SectorCount(maximum)),
            AVAILABLE,
            replace(SETTINGS, use_c2=c2),
            observe=changes.append,
        )
        output = reader.read(START, count, CancellationToken())

    assert output.pcm == SOURCE.read(
        SampleFramePosition(START * 588), SampleFrameCount(count * 588)
    )
    sweeps = 1 if c2 else 2
    assert len(observed.groups) == sweeps
    assert all(len(group) == 8 for group in observed.groups)
    assert all(request.count == maximum for request in observed.requests)
    assert reader.report.attempts == reader.report.independent_reads == 8 * sweeps
    for index in range(8):
        assert [group[index].start for group in observed.groups] == [
            START + payload * index - shift for shift in range(sweeps)
        ]
    assert len(changes) == 1 and changes[0].accepted
    assert changes[0].source.frames == count * 588


def test_matching_wrong_sweeps_can_pass_read_agreement() -> None:
    damaged = tuple((START + 62 * index) * 588 + 50 for index in range(8))
    drive = VirtualDrive(
        LAYOUT,
        SOURCE,
        faults=tuple(
            ReadFault(
                call, FaultKind.CORRUPT, corrupt_frames=damaged, disc_relative=True
            )
            for call in range(1, 17)
        ),
    )
    with drive.open(LAYOUT.media_id) as session:
        observed = ObservedSession(session)
        reader = SecureReader(
            AcquisitionSession(observed), drive.info, AVAILABLE, SETTINGS
        )
        output = reader.read(START, COUNT, CancellationToken())
    assert output.pcm != SOURCE.read(
        SampleFramePosition(START * 588), SampleFrameCount(COUNT * 588)
    )
    assert reader.report.attempts == len(observed.requests) == 8 * 2
    assert not reader.report.recovered_ranges


def test_overreading_option_keeps_interior_grouped_acquisition(tmp_path: Path) -> None:
    layout = DiscLayout(
        "grouped-overreading",
        (
            DiscTrack(1, SectorAddress(0), START),
            DiscTrack(2, START, SectorAddress(START + COUNT)),
            DiscTrack(3, SectorAddress(START + COUNT), SectorAddress(600)),
        ),
        SectorAddress(600),
    )
    drive = VirtualDrive(layout, SOURCE)
    plan = make_plan(
        drive.info,
        layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SETTINGS,
            overread=True,
            use_accuraterip=False,
        ),
    )
    results: list[PassResult] = []
    with drive.open(layout.media_id) as session:
        observed = ObservedSession(session)
        read_pass(
            AcquisitionSession(observed),
            plan,
            plan.tracks[0],
            ReadPass.TEST,
            DiscardAudio(),
            AccurateRipVerifier(layout, None, enabled=False),
            CancellationToken(),
            lambda _: None,
            lambda _: None,
            results.append,
        )
    assert results[-1].status == PassStatus.COMPLETE
    assert len(observed.groups) == 2
    assert results[-1].read_commands == 16


@pytest.mark.parametrize("after", [1, 7, 9, 16])
def test_cancelled_group_saves_each_attempt_without_a_report_callback(
    tmp_path: Path,
    after: int,
) -> None:
    drive = VirtualDrive(LAYOUT, SOURCE)
    plan = make_plan(
        drive.info,
        LAYOUT,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=SETTINGS),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    with drive.open(LAYOUT.media_id) as session:
        observed = ObservedSession(session, cancel_after=after)
        reader = SecureReader(
            AcquisitionSession(observed),
            drive.info,
            AVAILABLE,
            SETTINGS,
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(START, COUNT, token)

    snapshot = store.snapshot()
    assert reader.report.attempts == after
    assert sum(item.attempts for item in snapshot.attempts) == after
    assert sum(len(item.observations) for item in snapshot.attempts) == after
    assert reader.report.requested_sectors == after * 64
    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    with drive.open(LAYOUT.media_id) as session:
        retry = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            SETTINGS,
            saved=resumed.reading(ReadPass.COPY, 1),
        )
        output = retry.read(START, COUNT, CancellationToken())
    assert output.pcm == SOURCE.read(
        SampleFramePosition(START * 588), SampleFrameCount(COUNT * 588)
    )
    assert not resumed.snapshot().attempts
    assert retry.report.attempts + after <= 8 * SETTINGS.quality.attempts


def test_failed_group_keeps_earlier_and_later_blocks_separate() -> None:
    drive = VirtualDrive(LAYOUT, SOURCE, faults=(ReadFault(10, FaultKind.READ_ERROR),))
    with drive.open(LAYOUT.media_id) as session:
        observed = ObservedSession(session)
        reader = SecureReader(
            AcquisitionSession(observed), drive.info, AVAILABLE, SETTINGS
        )
        output = reader.read(START, COUNT, CancellationToken())
    assert output.pcm == SOURCE.read(
        SampleFramePosition(START * 588), SampleFrameCount(COUNT * 588)
    )
    assert len(observed.groups) == 2
    assert reader.report.read_errors == 1
    assert reader.report.attempts == len(observed.requests)
    assert reader.report.independent_reads == reader.report.attempts - 1


def test_cancel_during_comparison_preserves_unconsumed_group_observations(
    tmp_path: Path,
) -> None:
    drive = VirtualDrive(LAYOUT, SOURCE)
    plan = make_plan(drive.info, LAYOUT, [1], {}, tmp_path)
    store = SavedAudioStore.create(plan, tmp_path)
    token = CancellationToken()
    with drive.open(LAYOUT.media_id) as session:
        reader = SecureReader(
            session,
            drive.info,
            AVAILABLE,
            SETTINGS,
            progress=lambda update: token.cancel(),
            saved=store.reading(ReadPass.COPY, 1),
        )
        with pytest.raises(JobCancelled):
            reader.read(START, COUNT, token)
    assert reader.report.attempts == 16
    attempts = store.snapshot().attempts
    assert len(attempts) == 8
    assert all(item.attempts == len(item.observations) == 2 for item in attempts)


def test_previous_acquisition_id_never_becomes_fresh_later_in_group() -> None:
    drive = VirtualDrive(LAYOUT, SOURCE)
    with drive.open(LAYOUT.media_id) as session:

        class RepeatedID(ObservedSession):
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
                    block = self.source.read(request.start, request.count, cancel)
                    received(index, replace(block, acquisition_id=7, fresh=True))

        measured = AcquisitionSession(RepeatedID(session))
        measured.seen.add(7)
        returned: list[ReadBlock] = []
        measured.read_group(
            (
                ReadRequest(START, SectorCount(8)),
                ReadRequest(SectorAddress(18), SectorCount(8)),
            ),
            CancellationToken(),
            before_read=lambda index: None,
            received=lambda index, block: returned.append(block),
        )
    assert not any(block.fresh for block in returned)
    assert measured.nonfresh_reads == 2


@pytest.mark.parametrize("code", [DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT])
def test_grouped_read_respects_skip_errors(code: DeviceErrorCode) -> None:
    drive = VirtualDrive(LAYOUT, SOURCE)
    with drive.open(LAYOUT.media_id) as session:

        class FailedGroup(ObservedSession):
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
                before_read(0)
                raise DeviceError(code, "Unusable audio")

        schedule = ReadingSchedule(ReadPolicy(skip_errors=True))
        token = schedule.begin_pass(CancellationToken(), COUNT * 588)
        reader = SecureReader(
            AcquisitionSession(FailedGroup(session), schedule),
            drive.info,
            AVAILABLE,
            SETTINGS,
        )
        with pytest.raises(TrackReadAborted):
            reader.read(START, COUNT, token)
