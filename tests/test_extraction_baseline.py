"""Independent file tools retain the main window's normal interaction."""

from pathlib import Path

import pytest
from loudness.test_scanner import tone
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from splitting.test_split import write_audio

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.loudness import LoudnessDialog


def test_loudness_menu_opens_independent_window(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "tone.wav"
    write_audio(path, tone(1))
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        lambda *_args: ([str(path)], ""),
    )
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()

    window.menus.actions["replay_gain"].trigger()
    dialog = window.document_windows[-1]
    assert isinstance(dialog, LoudnessDialog)
    assert dialog.windowModality() == Qt.WindowModality.NonModal
    assert window.active_dialog is None

    dialog.scan_button.click()
    qtbot.waitUntil(lambda: not dialog.busy, timeout=5000)
    assert dialog.scan_result is not None
    window.disc_removed("removed-insertion")
    assert dialog.isVisible()
    dialog.close()
    assert not window.document_windows
    window.close()
