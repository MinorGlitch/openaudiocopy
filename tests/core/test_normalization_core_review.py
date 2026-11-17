"""Independent end-to-end probes for normalization measurements and failure handling."""

import struct
from pathlib import Path

import pytest
from core.test_selected_extraction import indexed_drive, read_wave

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.comparison import compare_file_passes
from openaudiocopy.core.jobs.control import ExtractionControl
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobProgress,
    PassComparison,
    PassStatus,
)
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFrameOffset,
    SampleFramePosition,
    SectorAddress,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.outputs.pcm import PcmSpool
from openaudiocopy.outputs.report import result_text

NORMALIZE = NormalizationSettings(enabled=True)


class ChangingLevel:
    def __init__(self) -> None:
        self.calls = 0

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        self.calls += 1
        value = self.calls * 100
        return struct.pack("<hh", value, -value) * count


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_gain_cannot_hide_different_original_reads(
    tmp_path: Path, mode: OutputMode
) -> None:
    pcm = ChangingLevel()
    layout = DiscLayout(
        "changing-level",
        (DiscTrack(1, SectorAddress(0), SectorAddress(1)),),
        SectorAddress(1),
    )
    drive = VirtualDrive(layout, pcm)
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=mode,
        operation=ExtractionOperation.TEST_COPY,
        normalization=NORMALIZE,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert pcm.calls == 2
    test, copy = result.file_passes
    assert (
        test.digest == copy.digest
    )  # The differing levels normalize to identical PCM.
    assert test.source_digest != copy.source_digest
    assert result.tracks[0].comparison == PassComparison.MISMATCH
    assert (
        compare_file_passes(result.file_passes, result.tracks)
        == PassComparison.MISMATCH
    )
    assert read_wave(result.outputs[0].path) == struct.pack("<hh", 32111, -32111) * 588


@pytest.mark.parametrize("kind", [ReadPass.TEST, ReadPass.COPY])
def test_skip_leaves_no_partial_normalized_file_and_preserves_progress(
    tmp_path: Path, kind: ReadPass
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=ExtractionOperation.TEST_COPY,
        normalization=NORMALIZE,
    )
    control = ExtractionControl()
    events: list[JobProgress] = []
    requested = False

    def progress(event: JobProgress) -> None:
        nonlocal requested
        events.append(event)
        phase = JobPhase.TESTING if kind == ReadPass.TEST else JobPhase.READING
        if not requested and event.phase == phase and event.track_number == 1:
            requested = control.skip_track((1, kind))

    result = ExtractionJob(
        plan, drive, control, ExtractionProgress(plan, progress)
    ).run()
    assert requested and result.phase == JobPhase.COMPLETED, result.failure
    first = result.tracks[0].pass_result(kind)
    assert first and first.status == PassStatus.SKIPPED
    assert events[-1].work_done == events[-1].work_total
    assert [e.work_done for e in events] == sorted(e.work_done for e in events)
    assert not tuple(plan.output_directory.rglob("*.pcm"))
    expected_numbers = [1, 2] if kind == ReadPass.TEST else [2]
    assert [o.track_numbers[0] for o in result.outputs] == expected_numbers


def test_gain_output_failure_keeps_source_pass_and_never_publishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        normalization=NORMALIZE,
    )

    def fail_write(self: PcmSpool, pcm: bytes) -> int:
        raise OSError("Simulated full output disk")

    monkeypatch.setattr(PcmSpool, "write", fail_write)
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.FAILED and not result.outputs
    assert result.tracks[0].passes[0].status == PassStatus.COMPLETE
    assert result.file_passes[0].status == PassStatus.FAILED
    assert not tuple(plan.output_directory.rglob("*.pcm"))


def test_negative_offset_padding_remains_incomplete_results(tmp_path: Path) -> None:
    raw = struct.pack("<hh", 100, -200) * 588
    layout = DiscLayout(
        "padding", (DiscTrack(1, SectorAddress(0), SectorAddress(1)),), SectorAddress(1)
    )
    drive = VirtualDrive(layout, MemoryPcm(raw))
    plan = make_plan(
        drive.info,
        layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            read_offset_frames=SampleFrameOffset(-47),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        normalization=NORMALIZE,
        operation=ExtractionOperation.TEST_COPY,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    expected = bytes(47 * 4) + struct.pack("<hh", 16055, -32111) * (588 - 47)
    assert read_wave(result.outputs[0].path) == expected
    assert result.tracks[0].comparison == PassComparison.INCOMPLETE
    assert all(
        c.coverage and not c.coverage.complete for c in result.tracks[0].checksums
    )
    assert (
        "Peak measured from delivered audio; source coverage is incomplete"
        in result_text(result)
    )
