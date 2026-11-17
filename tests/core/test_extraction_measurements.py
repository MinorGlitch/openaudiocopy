"""Explicit read work and elapsed phases, independent of rendered log text."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from core.test_secure_reader import AVAILABLE, LOW, PCM, drive
from core.test_selected_extraction import indexed_drive, interval

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.processing import ProcessingSink
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.jobs import runner as runner_module
from openaudiocopy.core.jobs.measurements import FileMeasurements
from openaudiocopy.core.jobs.model import JobPhase, PassStatus
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.measurements import ReadEffort
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryProgress
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import (
    FaultKind,
    PcmSource,
    ReadFault,
    VirtualDrive,
)


@pytest.mark.parametrize(
    "fault", [FaultKind.READ_ERROR, FaultKind.CORRUPT, FaultKind.CACHED]
)
def test_secure_work_counts_varied_window_sizes_and_every_attempt(
    fault: FaultKind,
) -> None:
    source = drive((ReadFault(1, fault, corrupt_frames=(7,)),))
    observed: list[ReadEffort] = []
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, LOW, effort=observed.append
        )
        block = reader.read(SectorAddress(0), SectorCount(2), CancellationToken())
        report = reader.report

    assert block.pcm == PCM[: 2 * 2352]
    # An initial read failure resolves after six clean originals. Conflicting
    # or cached PCM finishes the sixteen-read comparison round.
    attempts = 7 if fault == FaultKind.READ_ERROR else 16
    requested = 15 if fault == FaultKind.READ_ERROR else 33
    # First block cycles lengths 3,2,1.
    # The next clean block's two windows each contain three sectors.
    assert observed == [
        ReadEffort(interval(0, 1), 5, requested),
        ReadEffort(interval(1, 2), 6, 6),
    ]
    assert report.baseline_sectors == 11
    assert report.requested_sectors == requested + 6
    assert report.attempts == attempts + 2


def test_cancelled_attempt_keeps_work_without_claiming_complete_baseline() -> None:
    source = drive()
    cancel = CancellationToken()
    observed: list[ReadEffort] = []

    def progress(_event: RecoveryProgress) -> None:
        cancel.cancel()

    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session, source.info, AVAILABLE, LOW, progress, effort=observed.append
        )
        with pytest.raises(JobCancelled):
            reader.read(SectorAddress(0), SectorCount(1), cancel)

    assert observed == [ReadEffort(interval(0, 1), 5, 3)]
    assert reader.report.baseline_sectors == 5
    assert reader.report.requested_sectors == 3


def test_job_keeps_native_work_in_file_and_track_measurements(tmp_path: Path) -> None:
    source = drive((ReadFault(1, FaultKind.READ_ERROR),))
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            read_mode=ReadMode.SECURE,
            secure=LOW,
        ),
    )
    result = ExtractionJob(plan, source, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    work = result.tracks[0].recovery
    measured = result.file_passes[0].measurements
    assert work.baseline_sectors > 0
    assert work.requested_sectors > work.baseline_sectors
    assert measured.baseline_sectors == work.baseline_sectors
    assert measured.requested_sectors == work.requested_sectors
    assert (
        measured.quality_tenths
        == 1000 * work.baseline_sectors // work.requested_sectors
    )
    assert measured.duration_seconds > 0


def test_effort_uses_corrected_file_positions_and_keeps_shared_work(
    tmp_path: Path,
) -> None:
    source = indexed_drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.INDICES,
    )
    measurements = FileMeasurements(plan.output.files, correction=588)
    # Raw sectors 2..4 map to corrected sectors 1..3, straddling indices 00/01.
    measurements.effort(1, ReadEffort(interval(2, 4), 9, 36))
    measurements.reading(1, interval(1, 3), 2.5)
    first, second, third = (
        measurements.result(file.filename) for file in plan.output.files
    )
    assert first == second
    assert first.quality_tenths == 250
    assert first.read_seconds == 2.5 and first.shared_read
    assert third.quality_tenths is None and third.read_seconds == 0


@dataclass
class Clock:
    elapsed: float = 0.0

    def now(self) -> float:
        return self.elapsed


@dataclass
class TimedPcm:
    source: PcmSource
    clock: Clock

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        self.clock.elapsed += 2.0
        return self.source.read(start, count)


def timed[**P, R](
    function: Callable[P, R], clock: Clock, seconds: float
) -> Callable[P, R]:
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        clock.elapsed += seconds
        return function(*args, **kwargs)

    return wrapper


@pytest.mark.parametrize(
    "mode", [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.RANGE, OutputMode.INDICES]
)
def test_file_duration_measures_reads_and_finalization_but_not_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: OutputMode
) -> None:
    base = indexed_drive()
    clock = Clock()
    source = VirtualDrive(base.layout, TimedPcm(base._source, clock))
    monkeypatch.setattr("time.monotonic", clock.now)
    monkeypatch.setattr(
        ProcessingSink, "finish", timed(ProcessingSink.finish, clock, 5.0)
    )
    monkeypatch.setattr(
        runner_module, "publish_wave", timed(runner_module.publish_wave, clock, 100.0)
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, read_sectors=SectorCount(32)),
        output_mode=mode,
        operation=ExtractionOperation.TEST_COPY,
        normalization=NormalizationSettings(enabled=True),
        selection=interval(0, 12) if mode == OutputMode.RANGE else None,
    )
    result = ExtractionJob(plan, source, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.outputs
    range_file = mode in (OutputMode.IMAGE, OutputMode.RANGE)
    for file_pass in result.file_passes:
        assert file_pass.status == PassStatus.COMPLETE
        measured = file_pass.measurements
        assert measured.read_seconds == (4.0 if range_file else 2.0)
        assert measured.processing_seconds == 5.0
        assert measured.duration_seconds == (9.0 if range_file else 7.0)
        assert measured.shared_read == (mode == OutputMode.INDICES)
        assert measured.quality_tenths is None  # Burst mode has no secure baseline.
