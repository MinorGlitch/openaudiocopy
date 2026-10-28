"""Test success includes file processing, while original read evidence survives."""

from pathlib import Path

import pytest
from core.test_selected_extraction import indexed_drive
from core.test_silence_trimming import trim_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, PassStatus
from openaudiocopy.core.jobs.reading import DiscardAudio
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.normalization import NormalizationSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.outputs.logfile import read_report


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.CATALOG])
@pytest.mark.parametrize(
    ("trim", "normalize"), [(True, False), (False, True), (True, True)]
)
@pytest.mark.parametrize("outcome", ["complete", "cancel", "fail"])
def test_test_log_requires_completed_processing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: OutputMode,
    trim: bool,
    normalize: bool,
    outcome: str,
) -> None:
    drive = trim_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=ExtractionOperation.TEST,
        output_mode=mode,
        catalog=CatalogSettings(0, 15, 1, 2) if mode == OutputMode.CATALOG else None,
        trim_silence=trim,
        normalization=NormalizationSettings(enabled=normalize),
    )
    cancel = CancellationToken()

    def progress(event: JobProgress) -> None:
        if outcome == "cancel" and event.phase in (
            JobPhase.TRIMMING,
            JobPhase.PROCESSING,
        ):
            cancel.cancel()

    if outcome == "fail":

        def fail_processed_output(self: DiscardAudio, pcm: bytes) -> int:
            raise OSError("Processed test output failed")

        monkeypatch.setattr(DiscardAudio, "write", fail_processed_output)

    result = ExtractionJob(plan, drive, cancel, progress).run()

    read = result.tracks[0].passes[0]
    assert read.status == PassStatus.COMPLETE and read.digest is not None
    assert not result.outputs
    assert result.log_path is not None
    section = read_report(result.log_path).split("\nTrack  1\n", 1)[1]
    section = section.split("\nEnd of status report", 1)[0]
    source_label = "Test CRC"
    if trim or mode == OutputMode.CATALOG:
        source_label = "Source Test CRC"
    assert f"     {source_label} {read.digest.crc32}\n" in section

    if outcome == "complete":
        assert result.phase == JobPhase.COMPLETED
        assert result.file_passes[0].status == PassStatus.COMPLETE
        assert "     Test OK\n" in section
        assert "     Test CRC " in section
    else:
        phase = JobPhase.CANCELLED if outcome == "cancel" else JobPhase.FAILED
        status = PassStatus.CANCELLED if outcome == "cancel" else PassStatus.FAILED
        assert result.phase == phase
        assert result.file_passes[0].status == status
        assert result.file_passes[0].digest is None
        assert "     Test OK\n" not in section
        assert "     Test aborted\n" in section
        assert "There were errors" in section


def test_later_processing_cancellation_keeps_completed_track_success(
    tmp_path: Path,
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        operation=ExtractionOperation.TEST,
        trim_silence=True,
    )
    cancel = CancellationToken()

    def progress(event: JobProgress) -> None:
        if event.phase == JobPhase.TRIMMING and event.track_number == 2:
            cancel.cancel()

    result = ExtractionJob(plan, drive, cancel, progress).run()

    assert result.phase == JobPhase.CANCELLED
    assert result.log_path is not None
    text = read_report(result.log_path)
    first, second = text.split("\nTrack  1\n", 1)[1].split("\nTrack  2\n", 1)
    assert "     Test OK\n" in first
    assert "     Test OK\n" not in second
    assert "     Test aborted\n" in second
    assert "Extraction cancelled" in second
