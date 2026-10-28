"""Audition eligibility comes from real extraction, never an edited JobResult."""

from pathlib import Path

import pytest
from core.test_selected_extraction import interval
from pytestqt.qtbot import QtBot

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import PassComparison
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.virtual import FaultKind, ReadFault, demonstration_drive
from openaudiocopy.playback.audition import saved_auditions
from openaudiocopy.ui.workflows.audition import AuditionDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog

from .test_ui import close, window_for


@pytest.mark.parametrize("mode", tuple(OutputMode))
def test_reread_regions_from_a_completed_copy_are_playable(
    tmp_path: Path, mode: OutputMode
) -> None:
    drive = demonstration_drive(
        read_latency=0,
        faults=(
            ReadFault(5, FaultKind.CORRUPT, corrupt_frames=(3000,), disc_relative=True),
        ),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW),
            use_accuraterip=False,
            gap_policy=GapPolicy.NEXT,
        ),
        output_mode=mode,
        catalog=CatalogSettings(0, 9999, 0, 0) if mode == OutputMode.CATALOG else None,
        selection=interval(0, drive.layout.lead_out)
        if mode == OutputMode.RANGE
        else None,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.failure is None
    assert result.tracks[0].recovery.recovered_ranges
    assert not result.tracks[0].recovery.unresolved_ranges
    (audition,) = saved_auditions(result, plan)
    assert audition.track == 1
    assert audition.path.is_file()
    assert audition.reason == "Recovered by rereading"
    assert any(span.start <= 3000 < span.end for span in audition.suspicious)
    # A track row in an image must not start unrelated tracks.
    assert audition.whole.frames == plan.tracks[0].frames


@pytest.mark.parametrize("evidence", ["test_copy", "accuraterip"])
def test_actual_checksum_mismatch_offers_track_without_invented_positions(
    tmp_path: Path, evidence: str
) -> None:
    test_copy = evidence == "test_copy"
    drive = demonstration_drive(
        read_latency=0,
        faults=tuple(
            ReadFault(i, FaultKind.CORRUPT, corrupt_frames=(3000,), disc_relative=True)
            for i in (range(1, 100) if not test_copy else (1,))
        ),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY
        if test_copy
        else ExtractionOperation.COPY,
        accuraterip_file=None
        if test_copy
        else Path(__file__).parents[1] / "fixtures/accuraterip/virtual-disc.bin",
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.failure is None
    if test_copy:
        assert result.tracks[0].comparison == PassComparison.MISMATCH
    else:
        assert result.tracks[0].accuraterip.status == VerificationStatus.MISMATCH
    (audition,) = saved_auditions(result, plan)
    assert audition.suspicious == ()
    assert "exact position unknown" in audition.reason
    assert audition.whole.frames == plan.tracks[0].frames


def test_unresolved_failed_copy_still_cannot_publish_audio_for_audition(
    tmp_path: Path,
) -> None:
    drive = demonstration_drive(
        read_latency=0,
        faults=tuple(ReadFault(i, FaultKind.READ_ERROR) for i in range(1, 17)),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW),
        ),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.failure is not None
    assert result.tracks[0].recovery.unresolved_ranges
    assert result.outputs == ()
    assert saved_auditions(result, plan) == ()


def test_virtual_recovery_results_open_the_possible_errors_dialog(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _outputs = window_for(qtbot, tmp_path)
    controller = window.controller
    opened = []

    def inspect(dialog: AuditionDialog) -> int:
        item = dialog.positions.topLevelItem(0)
        assert item is not None and item.childCount() > 0
        assert "Recovered by rereading" in item.text(0)
        opened.append(dialog.choices)
        dialog.accept()
        return 0

    monkeypatch.setattr(AuditionDialog, "exec", inspect)
    try:
        controller.load_virtual("quick", Scenario.RECOVERABLE)
        assert controller.audio_drive is not None
        drive = controller.audio_drive
        assert isinstance(drive, HardwareDrive)
        discovered = discover_drive_layout(drive, CancellationToken())
        controller.audio_drive = drive.with_layout(discovered.layout)
        controller.settings.update(
            {"general/show_status": True, "drive/extraction/mode": "secure"}
        )
        window.model.check_all(False)
        window.model.tracks[0].checked = True
        progress = controller.start_extraction(tmp_path)
        qtbot.waitUntil(lambda: progress.job_result is not None, timeout=15000)
        assert progress.job_result is not None and progress.job_result.failure is None
        progress.accept()
        qtbot.waitUntil(lambda: isinstance(window.active_dialog, EngineResultsDialog))
        results = window.active_dialog
        assert isinstance(results, EngineResultsDialog)
        assert results.errors_button.isEnabled()
        results.errors_button.click()
        assert opened
        results.accept()
    finally:
        close(qtbot, window)
