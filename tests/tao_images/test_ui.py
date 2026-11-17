"""Candidate review remains asynchronous and never opts in to deletion."""

from pathlib import Path

from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from openaudiocopy.ui.workflows.tao_images import TaoImagesDialog


def test_virtual_example_is_scanned_and_requires_selection(
    qtbot: QtBot, tmp_path: Path
) -> None:
    dialog = TaoImagesDialog(demo_directory=tmp_path)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.open_example()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=10000)
    assert dialog.review is not None, dialog.status.text()
    assert dialog.candidates.topLevelItemCount() == 2
    assert dialog.selected_tracks() == ()
    assert not dialog.save_button.isEnabled()
    item = dialog.candidates.topLevelItem(0)
    assert item is not None
    item.setCheckState(0, Qt.CheckState.Checked)
    assert dialog.selected_tracks() == (2,)
    assert dialog.save_button.isEnabled()
    assert "00:38.000" in dialog.counts.text()
    dialog.close()


def test_closing_cancels_background_scan(qtbot: QtBot, tmp_path: Path) -> None:
    dialog = TaoImagesDialog(demo_directory=tmp_path)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.open_example()
    dialog.close()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=10000)
    qtbot.waitUntil(lambda: not dialog.isVisible())
    assert dialog.review is None


def test_main_command_is_nonmodal_and_independent_of_disc(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from openaudiocopy.preferences import Preferences
    from openaudiocopy.ui.main_window import MainWindow

    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite3",
    )
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    window.controller.media.timer.stop()
    window.show()
    try:
        action = window.menus.actions["remove_tao_gaps"]
        assert action.isEnabled()
        action.trigger()
        assert len(window.document_windows) == 1
        dialog = window.document_windows[0]
        assert isinstance(dialog, TaoImagesDialog)
        assert dialog.windowModality() == Qt.WindowModality.NonModal
        assert dialog.example_button.isVisible()
        assert window.active_dialog is None
        drive = window.controller.audio_drive
        assert drive is not None
        window.controller.media._clear("No CD")
        window.disc_removed(drive.layout.media_id)
        assert dialog.isVisible()
        dialog.close()
        assert not window.document_windows
    finally:
        window.close()
