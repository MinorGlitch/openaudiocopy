"""Test commands exercise the real extraction engine and progress window."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QFileDialog, QMessageBox, QPushButton
from pytestqt.qtbot import QtBot
from shiboken6 import isValid
from support.metadata_ui import window_for

from openaudiocopy.core.jobs.model import JobPhase, JobProgress, PassStatus
from openaudiocopy.core.models.units import SampleFrameCount
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
    EngineResultsDialog,
)
from openaudiocopy.ui.workflows.extraction_timing import ProgressClock, audio_position


@pytest.mark.parametrize("selected", [True, False])
@pytest.mark.parametrize("show_status", [True, False])
def test_f8_starts_without_setup_or_output_picker(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    selected: bool,
    show_status: bool,
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    window.show()
    controller = window.controller
    # Without a library match, the loaded CD would be looked up and reviewed
    # once the window is idle. That review is not part of this test.
    controller.settings.update(
        {"general/show_status": show_status, "general/handle_unknown_cd": False}
    )
    window.model.check_all(selected)
    controller.disc.tracks[0].copy_crc = "11223344"

    def unexpected_picker(*_args: object) -> str:
        pytest.fail("Test must not ask for an audio output folder")

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", unexpected_picker)
    controller.execute("test_tracks")
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    assert dialog.windowTitle() == "Testing Audio Data"
    assert len(dialog.plan.tracks) == 2
    assert not dialog.plan.settings.use_ctdb
    assert not dialog.plan.settings.allow_ctdb_repair
    assert dialog.plan.settings.use_accuraterip
    assert dialog.plan.destination == tmp_path / "test-results"
    assert not dialog.findChildren(QCheckBox)
    buttons = {button.text() for button in dialog.findChildren(QPushButton)}
    assert buttons == {"Skip Track", "Cancel"}
    assert dialog.filename.isHidden()

    qtbot.waitUntil(lambda: dialog.job_result is not None)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED
    assert controller.disc.tracks[0].copy_crc == "11223344"
    assert all(track.test_crc for track in controller.disc.tracks)
    # As in EAC, the progress window closed when the run ended.
    assert not isValid(dialog) or not dialog.isVisible()
    assert result.log_path is not None and result.log_path.exists()
    assert "CUETools DB verification" not in read_report(result.log_path)
    assert not result.outputs and not list(tmp_path.rglob("*.pcm"))
    assert all(item.status == VerificationStatus.NOT_RUN for item in result.ctdb)
    # The report replaces the progress window in the same step, so work that
    # waits for an idle window cannot open its own window in between. An
    # unshown report has nothing to clean up here and closes at once.
    if show_status:
        assert isinstance(window.active_dialog, EngineResultsDialog)
        window.active_dialog.accept()
    else:
        assert window.active_dialog is None


def test_virtual_test_uses_accuraterip_without_invoking_ctdb(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    window.controller.load_virtual("quick")
    window.model.check_all(False)
    window.model.check_rows([0], True)

    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("F8 must not invoke the CTDB copy-stream plugin")

    monkeypatch.setattr(CTDBProvider, "lookup", forbidden)
    window.controller.execute("test_tracks")
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED
    assert result.tracks[0].accuraterip.status == VerificationStatus.VERIFIED


def test_skip_button_runs_real_pass_skip_then_next_track(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    source = window.controller.audio_drive
    assert source is not None
    window.controller.load_drive(
        VirtualDrive(source.layout, MemoryPcm(bytes(28 * 2352)), read_latency=0.2)
    )
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes
    )
    window.controller.execute("test_tracks")
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    qtbot.waitUntil(lambda: dialog.skip_button.isEnabled())
    qtbot.mouseClick(dialog.skip_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: dialog.job_result is not None)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED
    assert result.tracks[0].passes[0].status == PassStatus.SKIPPED
    assert result.tracks[1].passes[0].status == PassStatus.COMPLETE
    assert result.tracks[0].digest is None and result.tracks[1].digest is not None


def test_image_window_uses_one_range_progress_group(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    dialog = window.controller.start_extraction(tmp_path, image=True)
    assert not dialog.total_progress.isVisible() and not dialog.skip_button.isVisible()
    first, second = dialog.plan.tracks
    total = sum(dialog.plan.read_range(t).frames for t in dialog.plan.tracks)
    event = JobProgress(
        dialog.plan.job_id,
        1,
        JobPhase.READING,
        second.source.number,
        SampleFrameCount(0),
        dialog.plan.read_range(second).frames,
        0,
        dialog.plan.total_work,
        "Reading",
    )
    dialog._progress(event)
    assert dialog.track_progress.bar.value() == round(
        100 * dialog.plan.read_range(first).frames / total
    )
    dialog.reject()


def test_verification_options_are_persistent_and_outside_progress(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    settings = window.controller.settings
    options = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(options)
    controls = options.pages["Audio Plugins"].controls
    enabled, repair = controls["ctdb"], controls["ctdb_repair"]
    assert isinstance(enabled, QCheckBox) and isinstance(repair, QCheckBox)
    enabled.setChecked(False)
    assert not repair.isEnabled()
    options.accept()
    assert settings.get("verification/ctdb") is False
    assert window.controller._plan_output(tmp_path).settings.use_ctdb is False


def test_file_writes_do_not_inflate_measured_cd_speed() -> None:
    clock = ProgressClock()
    clock.start(100)
    event = JobProgress(
        "job",
        1,
        JobPhase.TESTING,
        1,
        SampleFrameCount(0),
        SampleFrameCount(44100 * 20),
        0,
        44100 * 60,
        "Testing",
    )
    clock.update(event, 100)
    clock.update(
        replace(event, track_done=SampleFrameCount(44100 * 10), work_done=44100 * 10),
        105,
    )
    track, total = clock.values(105)
    assert track.percent == 50 and track.speed == "2.0 X"
    assert track.elapsed == "0:00:05" and track.remaining == "0:00:05"
    assert total.speed == "2.0 X"
    clock.update(
        replace(
            event,
            phase=JobPhase.WRITING,
            track_done=SampleFrameCount(0),
            work_done=44100 * 20,
        ),
        110,
    )
    clock.update(
        replace(
            event,
            phase=JobPhase.WRITING,
            track_done=SampleFrameCount(44100 * 20),
            work_done=44100 * 40,
        ),
        112,
    )
    track, total = clock.values(112)
    assert track.speed == "—" and total.speed == "0.8 X"
    assert total.elapsed == "0:00:12"
    clock.update(
        replace(
            event, phase=JobPhase.FINALIZING, track_number=None, work_done=44100 * 40
        ),
        113,
    )
    before, _ = clock.values(113)
    after, _ = clock.values(120)
    assert before == after
    assert audio_position(44100 * 61 + 588 * 25) == "01:01.33"
