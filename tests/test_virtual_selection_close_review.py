"""A vetoed close must retain a virtual request waiting behind saved cleanup."""

import wave
from pathlib import Path
from threading import Event

import pytest
from editor.test_verifier_ui import action
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot
from test_workspace_startup_selection import _pending_cleanup

from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.encoding.maintenance import QueueMaintenance
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.main_window import MainWindow


def test_virtual_request_survives_a_cancelled_close_during_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot
) -> None:
    document = _pending_cleanup(tmp_path)
    entered, release = Event(), Event()
    finish = QueueMaintenance.finish

    def delayed(self: QueueMaintenance, identifier: str) -> None:
        entered.set()
        if not release.wait(10):
            raise TimeoutError("Test did not release saved encoder cleanup")
        finish(self, identifier)

    monkeypatch.setattr(QueueMaintenance, "finish", delayed)
    source = tmp_path / "edited.wav"
    with wave.open(str(source), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(bytes.fromhex("01000200") * 1000)
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    owner = window.controller
    observations = []

    def cancel_after_tick(*_args: object) -> QMessageBox.StandardButton:
        release.set()
        qtbot.waitUntil(lambda: not owner.workspaces.busy)
        qtbot.wait(150)
        observations.append(
            window.closing
            and owner._pending_virtual == ("quick", Scenario.CLEAN)
            and owner.virtual_workspace is None
            and not owner.workspaces.closed
        )
        return QMessageBox.StandardButton.Cancel

    try:
        qtbot.waitUntil(entered.is_set)
        normal = owner.workspaces.current
        editor = EditorWindow(source, parent=window)
        window.show()
        window.show_document_window(editor)
        qtbot.waitUntil(lambda: editor.document is not None and not editor.busy)
        editor.select(10, 20)
        action(editor, "Delete").trigger()
        owner.load_virtual("quick", Scenario.CLEAN)
        assert owner.virtual_workspace is None
        monkeypatch.setattr(QMessageBox, "question", cancel_after_tick)
        window.close()

        assert observations == [True]
        assert not window.closing and window.isVisible() and editor.isVisible()
        qtbot.waitUntil(lambda: owner.virtual_workspace is not None)
        assert owner.virtual_workspace is not None
        assert owner.virtual_workspace.album.key == "quick"
        assert owner.workspaces.current is not normal
        assert not normal.encoders.closed
        assert owner._pending_virtual is None
        assert not owner._virtual_selection.isActive()
        assert not Path(document["staging"]).exists()
    finally:
        release.set()
        monkeypatch.setattr(
            QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
        )
        window.close()
        qtbot.waitUntil(lambda: owner.workspaces.closed, timeout=10000)
