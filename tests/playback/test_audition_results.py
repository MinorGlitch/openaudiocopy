"""Audition eligibility comes from real extraction, never an edited JobResult."""

import wave
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot
from support.drives import UnreadableSectorsDrive
from support.extraction_jobs import run_extraction
from support.indexed_disc import interval
from support.playback import region
from support.playback_ui import close, window_for

from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import PassComparison
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.virtual import FaultKind, ReadFault, demonstration_drive
from openaudiocopy.playback.audition import saved_auditions
from openaudiocopy.ui.workflows.audition import AuditionDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


@pytest.mark.parametrize("mode", tuple(OutputMode))
def test_reread_regions_from_a_completed_copy_are_playable(
    tmp_path: Path, mode: OutputMode
) -> None:
    drive = demonstration_drive(
        read_latency=0,
        faults=(
            # The second ordinary read of the first block differs from the first.
            ReadFault(2, FaultKind.CORRUPT, corrupt_frames=(3000,), disc_relative=True),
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
    result = run_extraction(plan, drive, CancellationToken())
    assert result.failure is None
    assert result.tracks[0].recovery.status == RecoveryStatus.RECOVERED
    # A secure block holds at most twenty sectors.
    assert result.tracks[0].recovery.reread_ranges == (interval(0, 20),)
    (audition,) = saved_auditions(result, plan)
    assert audition.track == 1
    assert audition.path.is_file()
    assert audition.reason == "Recovered by rereading"
    assert any(span.start <= 3000 < span.end for span in audition.suspicious)
    # A track row in an image must not start unrelated tracks.
    assert audition.whole.frames == plan.tracks[0].frames


@pytest.mark.parametrize("comparison_kind", ["test_copy", "accuraterip"])
def test_actual_checksum_mismatch_offers_track_without_invented_positions(
    tmp_path: Path, comparison_kind: str
) -> None:
    test_copy = comparison_kind == "test_copy"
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
    result = run_extraction(plan, drive, CancellationToken())
    assert result.failure is None
    if test_copy:
        assert result.tracks[0].comparison == PassComparison.MISMATCH
    else:
        assert result.tracks[0].accuraterip.status == VerificationStatus.MISMATCH
    (audition,) = saved_auditions(result, plan)
    assert audition.suspicious == ()
    assert "exact position unknown" in audition.reason
    assert audition.whole.frames == plan.tracks[0].frames


def test_unreadable_block_is_published_and_offered_as_suspicious(
    tmp_path: Path,
) -> None:
    # No command that covers one of the twenty sectors of the first block
    # succeeds, whether it reads the block or a single sector.
    first_block = range(0, 20)
    drive = UnreadableSectorsDrive(demonstration_drive(read_latency=0), first_block)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW),
            use_accuraterip=False,
        ),
    )
    result = run_extraction(plan, drive, CancellationToken())

    assert result.failure is None
    assert result.tracks[0].recovery.suspicious_ranges == (interval(0, 20),)
    (audition,) = saved_auditions(result, plan)
    assert audition.path == result.outputs[0].path
    assert audition.reason == "Suspicious positions"
    # The dialog plays two seconds around the delivered silence.
    assert audition.suspicious == (region(0, 20 * 588 + 88200),)
    with wave.open(str(audition.path)) as stream:
        assert stream.readframes(20 * 588) == bytes(20 * 2352)


def test_virtual_recovery_results_open_the_possible_errors_dialog(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _outputs = window_for(qtbot, tmp_path)
    controller = window.controller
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
        audition = window.active_dialog
        assert isinstance(audition, AuditionDialog)
        item = audition.positions.topLevelItem(0)
        assert item is not None and item.childCount() > 0
        assert "Recovered by rereading" in item.text(0)
        audition.inspect_button.click()
        from openaudiocopy.ui.editor.window import EditorWindow

        inspector = window.active_dialog
        assert isinstance(inspector, EditorWindow)
        qtbot.waitUntil(
            lambda: inspector.document is not None and not inspector.busy, timeout=15000
        )
        assert inspector.read_only
        assert inspector.view.canvas.data is not None
        inspector.reject()
        qtbot.waitUntil(lambda: window.active_dialog is audition)

        selected = item.child(0)
        assert selected is not None
        audition.positions.setCurrentItem(selected)
        source = results.auditions[0].path
        original_audio = source.read_bytes()
        log = results.job_result.log_path
        assert log is not None
        original_log = log.read_bytes()
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args: QMessageBox.StandardButton.Discard,
        )
        audition.glitch_button.click()
        editor = window.active_dialog
        assert isinstance(editor, EditorWindow)
        qtbot.waitUntil(
            lambda: editor.preview is not None and not editor.busy, timeout=15000
        )
        assert editor.document is not None
        assert editor.document.protected_source == source.resolve()
        assert editor.selected_region() == results.auditions[0].suspicious[0]
        editor.commands.apply_preview()
        qtbot.waitUntil(lambda: not editor.busy)
        editor.reject()
        qtbot.waitUntil(lambda: window.active_dialog is audition)
        assert source.read_bytes() == original_audio
        assert log.read_bytes() == original_log
        audition.accept()
        qtbot.waitUntil(lambda: window.active_dialog is results)
        results.accept()
    finally:
        close(qtbot, window)
