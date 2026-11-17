"""Independent grouped-reader checks through extraction and saved-read recovery."""

import random
import wave
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_grouped_secure import SETTINGS, SOURCE, ObservedSession

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadRequest, ReadSession
from openaudiocopy.core.extraction.secure.reader import SecureReader, SecureReadError
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.jobs.reading import AcquisitionSession
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import (
    ReadMode,
    ReadObservation,
    RecoveryQuality,
)
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.sample_slips import SampleSlip
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.outputs.saved_audio import SavedAudioStore

LAYOUT = DiscLayout(
    "grouped-review",
    (
        DiscTrack(1, SectorAddress(0), SectorAddress(10)),
        DiscTrack(2, SectorAddress(10), SectorAddress(506)),
        DiscTrack(3, SectorAddress(506), SectorAddress(600)),
    ),
    SectorAddress(600),
)


class InterruptedDrive:
    def __init__(self, after: int) -> None:
        self.drive = VirtualDrive(LAYOUT, SOURCE)
        self.after = after
        self.observed: ObservedSession | None = None

    @property
    def info(self) -> DriveInfo:
        return self.drive.info

    @property
    def layout(self) -> DiscLayout:
        return self.drive.layout

    @contextmanager
    def open(
        self, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Iterator[ReadSession]:
        with self.drive.open(media_id, cancel=cancel) as session:
            self.observed = ObservedSession(session, cancel_after=self.after)
            yield self.observed


@pytest.mark.parametrize("after", (1, 7, 9, 16))
@pytest.mark.parametrize("checkpoint", (False, True))
def test_cancelled_collection_preserves_file_read_measurements(
    tmp_path: Path,
    after: int,
    checkpoint: bool,
) -> None:
    drive = InterruptedDrive(after)
    plan = make_plan(
        drive.info,
        LAYOUT,
        [2],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SETTINGS,
            use_accuraterip=False,
        ),
    )
    saved = SavedAudioStore.create(plan, tmp_path)
    snapshots: list[JobResult] = []
    result = ExtractionJob(
        plan,
        drive,
        CancellationToken(),
        saved_audio=saved,
        checkpoint=snapshots.append if checkpoint else None,
    ).run()

    assert result.phase == JobPhase.CANCELLED
    assert result.saved_audio is not None
    assert drive.observed is not None
    assert drive.observed.groups
    assert len(drive.observed.requests) == after
    report = result.tracks[0].passes[0].recovery
    measurements = result.file_passes[0].measurements
    assert report.attempts == after
    assert measurements.baseline_sectors == report.baseline_sectors
    assert measurements.requested_sectors == report.requested_sectors == after * 64

    # This unit test exercises the raw reader with and without checkpoint
    # callbacks. Application resume/publication is covered by recovery tests.
    from openaudiocopy.application.recovery.results import combine_attempts

    destination = tmp_path / "continued"
    destination.mkdir()
    continued_plan = replace(plan, destination=destination)
    store = SavedAudioStore.reopen(
        result.saved_audio, continued_plan, CancellationToken()
    )
    continued = ExtractionJob(
        continued_plan,
        VirtualDrive(LAYOUT, SOURCE),
        CancellationToken(),
        saved_audio=store,
    ).run()
    resumed = combine_attempts(result, continued)
    assert resumed.phase == JobPhase.COMPLETED, resumed.failure
    assert resumed.saved_audio is not None and not resumed.saved_audio.attempts
    final_report = resumed.tracks[0].passes[0].recovery
    final_measurements = resumed.file_passes[0].measurements
    assert final_measurements.baseline_sectors == final_report.baseline_sectors
    assert final_measurements.requested_sectors == final_report.requested_sectors
    assert final_report.attempts <= 8 * SETTINGS.quality.attempts
    assert final_measurements.quality_tenths == (
        1000 * final_report.baseline_sectors // final_report.requested_sectors
    )
    with wave.open(str(resumed.outputs[0].path), "rb") as stream:
        actual = stream.readframes(stream.getnframes())
    assert actual == SOURCE.read(
        SampleFramePosition(10 * 588), SampleFrameCount(496 * 588)
    )


@pytest.mark.parametrize(
    "fault",
    (
        ReadFault(1, FaultKind.READ_ERROR),
        ReadFault(5, FaultKind.SHORT_READ),
        ReadFault(5, FaultKind.CACHED),
        ReadFault(1, FaultKind.SHIFT, shift_frames=7),
        ReadFault(5, FaultKind.SHIFT, shift_frames=-7),
        ReadFault(
            1, FaultKind.C2_ERROR, c2_masks=((4 * 588 + 250, 0xF),), disc_relative=True
        ),
        ReadFault(
            1,
            FaultKind.SAMPLE_SLIP,
            sample_slips=(SampleSlip(4 * 1176 + 500, remove=1),),
            disc_relative=True,
        ),
        ReadFault(
            5,
            FaultKind.SAMPLE_SLIP,
            sample_slips=(SampleSlip(4 * 1176 + 500, repeat=1),),
            disc_relative=True,
        ),
        ReadFault(
            5,
            FaultKind.CORRUPT,
            corrupt_frames=tuple(range(4 * 588 + 200, 4 * 588 + 350, 6)),
            disc_relative=True,
        ),
    ),
)
def test_group_faults_preserve_exact_audio_and_packet_statistics(
    fault: ReadFault,
) -> None:
    layout = DiscLayout(
        "grouped-fault-review",
        (DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
        SectorAddress(12),
    )
    pcm = random.Random(57712).randbytes(12 * 2352)
    drive = VirtualDrive(layout, MemoryPcm(pcm), faults=(fault,))
    with drive.open(layout.media_id) as session:
        observed = ObservedSession(session)
        reader = SecureReader(
            AcquisitionSession(observed),
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588)),
            replace(SETTINGS, use_c2=fault.kind == FaultKind.C2_ERROR),
            block_sectors=SectorCount(1),
        )
        actual = reader.read(SectorAddress(4), SectorCount(4), CancellationToken())

    assert observed.groups
    assert actual.pcm == pcm[4 * 2352 : 8 * 2352]
    assert reader.report.attempts == len(observed.requests)
    assert reader.report.requested_sectors == sum(
        request.count for request in observed.requests
    )
    assert reader.report.attempts <= 4 * SETTINGS.quality.attempts


def test_prefetched_faults_do_not_report_new_progress_after_a_speed_change() -> None:
    layout = DiscLayout(
        "grouped-feedback-review",
        (DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
        SectorAddress(12),
    )
    pcm = random.Random(57713).randbytes(12 * 2352)
    faults = tuple(
        ReadFault(
            index + 1,
            FaultKind.CORRUPT,
            corrupt_frames=((4 + index) * 588 + 250,),
            disc_relative=True,
        )
        for index in range(3)
    )
    drive = VirtualDrive(layout, MemoryPcm(pcm), faults=faults)
    notifications: list[tuple[int, ReadObservation]] = []
    with drive.open(layout.media_id) as session:
        observed = ObservedSession(session)
        reader = SecureReader(
            AcquisitionSession(observed),
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588)),
            SETTINGS,
            block_sectors=SectorCount(1),
            observe=lambda update: notifications.append(
                (len(observed.requests), update)
            ),
        )
        actual = reader.read(SectorAddress(4), SectorCount(4), CancellationToken())

    assert actual.pcm == pcm[4 * 2352 : 8 * 2352]
    assert notifications[0][0] == 8
    for previous, current in zip(notifications, notifications[1:], strict=False):
        assert current[0] > previous[0]
    assert len(observed.requests) == 8 + 3 * 14


@pytest.mark.parametrize("problem", ("reused_id", "not_fresh", "c2"))
def test_group_membership_cannot_make_unusable_observations_acceptable(
    problem: str,
) -> None:
    layout = DiscLayout(
        "grouped-refusal-review",
        (DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
        SectorAddress(12),
    )
    pcm = random.Random(57714).randbytes(12 * 2352)
    faults = ()
    if problem == "c2":
        faults = tuple(
            ReadFault(
                call,
                FaultKind.C2_ERROR,
                c2_masks=((4 * 588 + 250, 0xF),),
                disc_relative=True,
            )
            for call in range(1, 100)
        )
    drive = VirtualDrive(layout, MemoryPcm(pcm), faults=faults)

    class UnusableSession(ObservedSession):
        def changed(self, block: ReadBlock) -> ReadBlock:
            if problem == "reused_id":
                return replace(block, acquisition_id=7, fresh=True)
            if problem == "not_fresh":
                return replace(block, fresh=False)
            return block

        def read(
            self,
            start: SectorAddress,
            count: SectorCount,
            cancel: CancellationToken,
            *,
            bypass_cache: bool = False,
            c2: bool = False,
        ) -> ReadBlock:
            return self.changed(
                super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)
            )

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
            super().read_group(
                requests,
                cancel,
                before_read=before_read,
                received=lambda index, block: received(index, self.changed(block)),
                bypass_cache=bypass_cache,
                c2=c2,
            )

    with drive.open(layout.media_id) as session:
        observed = UnusableSession(session)
        reader = SecureReader(
            AcquisitionSession(observed),
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588)),
            replace(SETTINGS, use_c2=problem == "c2"),
            block_sectors=SectorCount(1),
        )
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(4), SectorCount(4), CancellationToken())

    assert observed.groups
    assert reader.report.attempts == len(observed.requests)
    assert reader.report.unresolved_ranges
    if problem == "c2":
        assert reader.report.c2_marked_frames >= SETTINGS.quality.attempts
    else:
        assert reader.report.nonfresh_reads >= SETTINGS.quality.attempts - 1


@pytest.mark.parametrize(
    "operation", (ExtractionOperation.COPY, ExtractionOperation.TEST_COPY)
)
def test_clean_group_keeps_completed_overlap_history_without_checkpoints(
    tmp_path: Path,
    operation: ExtractionOperation,
) -> None:
    layout = DiscLayout(
        "grouped-storage-review",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(4)),
            DiscTrack(2, SectorAddress(4), SectorAddress(8)),
            DiscTrack(3, SectorAddress(8), SectorAddress(12)),
        ),
        SectorAddress(12),
    )
    pcm = random.Random(57715).randbytes(12 * 2352)
    drive = VirtualDrive(layout, MemoryPcm(pcm))
    plan = make_plan(
        drive.info,
        layout,
        [2],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            read_sectors=SectorCount(1),
            secure=SETTINGS,
            use_accuraterip=False,
        ),
        operation=operation,
    )
    saved = SavedAudioStore.create(plan, tmp_path)
    result = ExtractionJob(
        plan,
        drive,
        CancellationToken(),
        saved_audio=saved,
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    snapshot = saved.snapshot()
    assert not snapshot.attempts
    assert snapshot.previous_read is not None
    previous = saved.reading(ReadPass.COPY, 2).previous_read(
        layout.media_id, CancellationToken()
    )
    assert previous is not None
    assert previous.completed_read_count == len(previous.observations) == 2
    assert previous.pcm == pcm[7 * 2352 : 8 * 2352]
    for original in previous.observations:
        first = original.start * 2352
        assert original.pcm == pcm[first : first + len(original.pcm)]
    assert snapshot.path.stat().st_size == snapshot.size
    with wave.open(str(result.outputs[0].path), "rb") as stream:
        assert stream.readframes(stream.getnframes()) == pcm[4 * 2352 : 8 * 2352]


@pytest.mark.parametrize("failed_sector", (4, 5))
def test_failed_group_block_preserves_all_later_observations_without_checkpoints(
    tmp_path: Path,
    failed_sector: int,
) -> None:
    layout = DiscLayout(
        "grouped-pending-review",
        (DiscTrack(1, SectorAddress(0), SectorAddress(12)),),
        SectorAddress(12),
    )
    pcm = random.Random(57716).randbytes(12 * 2352)
    drive = VirtualDrive(
        layout,
        MemoryPcm(pcm),
        faults=tuple(
            ReadFault(
                call,
                FaultKind.C2_ERROR,
                c2_masks=((failed_sector * 588 + 250, 0xF),),
                disc_relative=True,
            )
            for call in range(1, 100)
        ),
    )
    settings = replace(SETTINGS, use_c2=True)
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=settings),
    )
    store = SavedAudioStore.create(plan, tmp_path)
    available = SampleRange(SampleFramePosition(0), SampleFramePosition(12 * 588))
    with drive.open(layout.media_id) as session:
        observed = ObservedSession(session)
        reader = SecureReader(
            AcquisitionSession(observed),
            drive.info,
            available,
            settings,
            saved=store.reading(ReadPass.COPY, 1),
            block_sectors=SectorCount(1),
        )
        with pytest.raises(SecureReadError):
            reader.read(SectorAddress(4), SectorCount(4), CancellationToken())

    assert len(observed.groups) == 1
    snapshot = store.snapshot()
    by_start = {item.source.start // 588: item for item in snapshot.attempts}
    assert set(by_start) == set(range(failed_sector, 8))
    assert by_start[failed_sector].attempts == SETTINGS.quality.attempts
    assert by_start[failed_sector].assessed
    for sector in range(failed_sector + 1, 8):
        assert by_start[sector].attempts == 1
        assert len(by_start[sector].observations) == 1
        assert not by_start[sector].assessed

    resumed = SavedAudioStore.reopen(snapshot, plan, CancellationToken())
    clean_drive = VirtualDrive(layout, MemoryPcm(pcm))
    with clean_drive.open(layout.media_id) as session:
        retry = SecureReader(
            session,
            clean_drive.info,
            available,
            replace(settings, quality=RecoveryQuality.HIGH),
            saved=resumed.reading(ReadPass.COPY, 1),
            block_sectors=SectorCount(1),
        )
        actual = retry.read(SectorAddress(4), SectorCount(4), CancellationToken())

    assert actual.pcm == pcm[4 * 2352 : 8 * 2352]
    assert not resumed.snapshot().attempts
