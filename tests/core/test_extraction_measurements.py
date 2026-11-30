"""Explicit read work and elapsed phases, independent of rendered log text."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from core.test_selected_extraction import indexed_drive, interval
from small_disc import AVAILABLE, LOW, PCM, drive

from openaudiocopy.core.control import CancellationToken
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
from openaudiocopy.core.models.recovery import ReadMode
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
def test_secure_work_counts_every_command_of_a_reread_block(fault: FaultKind) -> None:
    # Six sectors in blocks of four: the first block's second read fails, so it
    # takes one round of sixteen more. The second block repeats two sectors.
    source = drive((ReadFault(2, fault, corrupt_frames=(7,)),))
    observed: list[ReadEffort] = []
    with source.open(source.layout.media_id) as session:
        reader = SecureReader(
            session,
            source.info,
            AVAILABLE,
            LOW,
            effort=observed.append,
            block_sectors=SectorCount(4),
        )
        block = reader.read(SectorAddress(0), SectorCount(6), CancellationToken())
        report = reader.report

    assert block.pcm == PCM[: 6 * 2352]
    assert observed == [
        ReadEffort(interval(0, 4), baseline_sectors=8, requested_sectors=18 * 4),
        ReadEffort(interval(4, 6), baseline_sectors=8, requested_sectors=8),
    ]
    assert report.read_commands == 18 + 2
    assert report.read_errors == (fault == FaultKind.READ_ERROR)
    assert report.nonfresh_reads == (fault == FaultKind.CACHED)
    assert report.reread_ranges == (interval(0, 4),)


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
    # The twelve-sector track is one block: two ordinary reads, the first of
    # which failed, and one round of sixteen rereads.
    assert result.tracks[0].recovery.read_commands == 18
    measured = result.file_passes[0].measurements
    assert measured.baseline_sectors == 2 * 12
    assert measured.requested_sectors == 18 * 12
    assert measured.quality_tenths == 111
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
