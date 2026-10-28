"""Inclusive EAC range controls and the actual selection-to-extraction workflow."""

from pathlib import Path

import pytest
from core.test_selected_extraction import PCM, indexed_drive, read_wave
from PySide6.QtWidgets import QDialogButtonBox, QFileDialog
from pytestqt.qtbot import QtBot

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.copy_range import CopyRangeDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


def make_window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"drive/extraction/mode": "burst", "general/show_status": False})
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.controller.load_drive(indexed_drive())
    window.show()
    return window


def test_range_snaps_use_inclusive_last_sector_and_detected_gap(qtbot: QtBot) -> None:
    dialog = CopyRangeDialog(disc_layout=indexed_drive().layout)
    qtbot.addWidget(dialog)
    assert dialog.selected_range == (0, 12)
    assert dialog.end_position.position == 11
    dialog.start_position.set_position(5)
    dialog.end_position.set_position(5)
    assert dialog.selected_range == (5, 6)
    assert dialog.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    assert dialog.total_length.text() == "00:00.01"
    dialog.start_position.snap_gap.click()
    assert dialog.start_position.position == 6
    dialog.end_position.snap_gap.click()
    assert dialog.end_position.position == 5
    dialog.end_position.snap_track.click()
    assert dialog.end_position.position == 7
    dialog.start_position.set_position(0)
    assert dialog.start_position.track.text() == "1"
    assert dialog.start_position.relative_time.text().startswith("−")


@pytest.mark.parametrize("compressed", [False, True])
def test_range_save_as_starts_real_job_without_overwriting_track_crcs(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    from encoding.helpers import decode

    window = make_window(qtbot, tmp_path)
    try:
        track = window.controller.disc.tracks[0]
        track.test_crc, track.copy_crc = "12345678", "87654321"
        extension = "flac" if compressed else "wav"
        calls = []
        path = tmp_path / f"Chosen range.{extension}"

        def save(*args: object) -> tuple[str, str]:
            calls.append(args)
            assert not window.controller.playback.service.busy
            return str(path), ""

        monkeypatch.setattr(QFileDialog, "getSaveFileName", save)
        window.controller.execute("range_compressed" if compressed else "range_wav")
        selection = window.active_dialog
        assert isinstance(selection, CopyRangeDialog)
        selection.start_position.set_position(3)
        selection.end_position.set_position(3)
        selection.accept()
        qtbot.waitUntil(
            lambda: isinstance(window.active_dialog, EngineExtractionDialog)
        )
        progress = window.active_dialog
        assert isinstance(progress, EngineExtractionDialog)
        qtbot.waitUntil(lambda: progress.job_result is not None, timeout=15000)
        assert (
            progress.job_result is not None
            and progress.job_result.phase == JobPhase.COMPLETED
        )
        assert len(calls) == 1 and calls[0][1] == "Save Waveform"
        assert (decode(path) if compressed else read_wave(path)) == PCM[
            3 * 2352 : 4 * 2352
        ]
        assert track.test_crc == "12345678" and track.copy_crc == "87654321"
        assert track.copy_status.startswith("Range:")
        assert not progress.skip_button.isVisible()
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize("when", ["before-save", "inside-save"])
def test_pending_shutdown_does_not_start_range_dialog_or_job(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    window = make_window(qtbot, tmp_path)
    calls = []

    def save(*args: object) -> tuple[str, str]:
        calls.append(args)
        window.close()
        return str(tmp_path / "Never.wav"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save)
    window.controller.execute("range_wav")
    selection = window.active_dialog
    assert isinstance(selection, CopyRangeDialog)
    selection.accept()
    if when == "before-save":
        window.close()
    qtbot.waitUntil(lambda: not window.isVisible())
    qtbot.wait(20)
    assert len(calls) == (when == "inside-save")
    assert not window.controller.engine.busy
    assert not (tmp_path / "Never.wav").exists()


def test_indices_command_discovers_then_extracts_selected_track(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = make_window(qtbot, tmp_path)
    try:
        window.controller.load_virtual("quick")
        window.model.check_all(False)
        window.model.tracks[2].checked = True
        monkeypatch.setattr(
            window.controller, "_choose_output_directory", lambda: tmp_path
        )
        window.controller.execute("indices_wav")
        qtbot.waitUntil(
            lambda: isinstance(window.active_dialog, EngineExtractionDialog),
            timeout=15000,
        )
        progress = window.active_dialog
        assert isinstance(progress, EngineExtractionDialog)
        qtbot.waitUntil(lambda: progress.job_result is not None, timeout=15000)
        result = progress.job_result
        assert result is not None and result.phase == JobPhase.COMPLETED
        assert [o.path.name[:5] for o in result.outputs] == ["03.01", "03.02"]
        assert [t.number for t in result.tracks] == [3]
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
