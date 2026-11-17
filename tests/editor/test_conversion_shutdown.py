"""Conversion confirmations settle safely when their editor or application closes."""

from pathlib import Path

import pytest
from playback.test_playback import region
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.editor import opening
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.main_window import MainWindow

from .test_repair_import import repair_editor, repair_file


@pytest.fixture(autouse=True)
def discard_on_close(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
    )


def visible_confirmation(editor: EditorWindow) -> QMessageBox | None:
    return next(
        (box for box in editor.findChildren(QMessageBox) if box.isVisible()),
        None,
    )


@pytest.mark.parametrize("suffix", [".wav", ".flac"])
@pytest.mark.parametrize("quit_application", [True, False])
def test_close_during_conversion_confirmation(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    quit_application: bool,
) -> None:
    path = repair_file(tmp_path, suffix)
    original = path.read_bytes()
    conversions = []
    monkeypatch.setattr(
        opening, "convert_document", lambda *_args, **_kwargs: conversions.append(True)
    )

    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    editor = EditorWindow(path, parent=window)
    window.show_document_window(editor)

    prompts = []
    closed = []
    editor.destroyed.connect(lambda: closed.append(True))
    timer = QTimer(window)

    def close_when_confirming() -> None:
        prompt = visible_confirmation(editor)
        if prompt is None:
            return
        prompts.append([button.text() for button in prompt.buttons()])
        timer.stop()
        if quit_application:
            window.quit_action.trigger()
        else:
            editor.close()

    timer.timeout.connect(close_when_confirming)
    timer.start(10)
    try:
        qtbot.waitUntil(lambda: bool(closed), timeout=10000)
        assert len(prompts) == 1
        assert "Convert to CD quality" in prompts[0]
        assert not conversions
        assert not window.document_windows
        assert path.read_bytes() == original
        if quit_application:
            qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)
        else:
            assert window.isVisible() and not window.closing
    finally:
        timer.stop()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)


@pytest.mark.parametrize("suffix", [".wav", ".flac"])
@pytest.mark.parametrize("accept", [True, False])
def test_conversion_buttons_preserve_repair_scope(
    qtbot: QtBot, tmp_path: Path, suffix: str, accept: bool
) -> None:
    path = repair_file(tmp_path, suffix)
    original = path.read_bytes()
    selected = region(400, 900)

    with repair_editor(qtbot, path, selected) as editor:
        qtbot.waitUntil(lambda: visible_confirmation(editor) is not None)
        prompt = visible_confirmation(editor)
        assert prompt is not None
        closed = []
        prompt.destroyed.connect(lambda: closed.append(True))

        if accept:
            button = next(
                button
                for button in prompt.buttons()
                if prompt.buttonRole(button) == QMessageBox.ButtonRole.AcceptRole
            )
        else:
            button = prompt.button(QMessageBox.StandardButton.Cancel)
        assert button is not None
        button.click()

        qtbot.waitUntil(lambda: bool(closed))
        if accept:
            qtbot.waitUntil(lambda: editor.preview is not None and not editor.busy)
            assert editor._operation_region == selected
        else:
            assert editor.document is None
            assert editor.preview is None
            assert editor.initial_effect is None
            assert editor.initial_selection is None
        assert path.read_bytes() == original


def test_hiding_editor_also_closes_conversion_confirmation(
    qtbot: QtBot, tmp_path: Path
) -> None:
    path = repair_file(tmp_path, ".wav")
    original = path.read_bytes()

    with repair_editor(qtbot, path, region(400, 900)) as editor:
        qtbot.waitUntil(lambda: visible_confirmation(editor) is not None)
        prompt = visible_confirmation(editor)
        assert prompt is not None
        closed = []
        prompt.destroyed.connect(lambda: closed.append(True))
        editor.reject()

        qtbot.waitUntil(lambda: editor._dismissed and bool(closed))
        assert editor.document is None
        assert not editor.busy
        assert path.read_bytes() == original
