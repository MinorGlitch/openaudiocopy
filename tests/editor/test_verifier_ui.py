"""Independent UI probes for editor controls and nested workflow shutdown."""

import struct
import wave
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from playback.test_playback import Output
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot
from test_ctdb_repair_integration import setup_repair

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.editor.effects import Effect
from openaudiocopy.core.jobs.model import PassComparison
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.playback.model import PlaybackState
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.editor.inspection import ComparisonInspector
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.audition import AuditionDialog
from openaudiocopy.ui.workflows.compare_audio import CompareAudioDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "source.wav"
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(
            b"".join(struct.pack("<hh", index, -index) for index in range(16000))
        )
    return path


@pytest.fixture
def editor(
    source: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> Iterator[EditorWindow]:
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
    )
    service = PlaybackService(output_factory=Output)
    dialog = EditorWindow(source, service)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.document is not None and not dialog.busy)
    yield dialog
    dialog.reject()
    qtbot.waitUntil(lambda: dialog._dismissed)
    qtbot.waitUntil(service.shutdown)


def action(dialog: EditorWindow, name: str) -> QAction:
    return next(item for item in dialog.findChildren(QAction) if item.text() == name)


def test_actual_menu_preview_history_and_selection_export(
    editor: EditorWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert editor.document is not None
    document = editor.document
    original = document.snapshot.read(0, 16000, CancellationToken())
    editor.start.setValue(10)
    editor.end.setValue(15)
    qtbot.mouseClick(editor.view.zoom_selection, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not editor.busy)
    assert (editor.view.canvas.first, editor.view.canvas.end) == (10, 15)
    action(editor, "Reverse").trigger()
    qtbot.waitUntil(lambda: editor.preview is not None and not editor.busy)
    assert document.snapshot.read(0, 16000, CancellationToken()) == original
    qtbot.mouseClick(editor.discard_button, Qt.MouseButton.LeftButton)
    assert not document.modified
    action(editor, "Reverse").trigger()
    qtbot.waitUntil(lambda: editor.preview is not None and not editor.busy)
    qtbot.mouseClick(editor.apply_button, Qt.MouseButton.LeftButton)
    expected = b"".join(
        struct.pack("<hh", index, -index) for index in (14, 13, 12, 11, 10)
    )
    assert document.snapshot.read(10, 5, CancellationToken()) == expected
    editor.undo_action.trigger()
    assert not document.modified
    editor.redo_action.trigger()
    assert document.modified
    destination = tmp_path / "selection.wav"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_args: (str(destination), "WAV audio (*.wav)"),
    )
    action(editor, "Export selection…").trigger()
    qtbot.waitUntil(lambda: not editor.runner.busy)
    assert document.modified
    with wave.open(str(destination), "rb") as output:
        assert output.getnframes() == 5
        assert output.readframes(5) == expected


def test_cancel_application_close_keeps_editor_playback_working(
    source: Path,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    outputs: list[Output] = []

    def factory() -> Output:
        result = Output()
        outputs.append(result)
        return result

    dialog = EditorWindow(source, parent=window)
    dialog.playback._worker.factory = factory
    window.show()
    window.show_document_window(dialog)
    qtbot.waitUntil(lambda: dialog.document is not None and not dialog.busy)
    dialog.select(10, 20)
    action(dialog, "Delete").trigger()
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Cancel
    )
    try:
        window.close()
        qtbot.waitUntil(lambda: not window.closing)
        assert window.isVisible() and dialog.isVisible()
        qtbot.mouseClick(dialog.transport.play_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: bool(outputs) and bool(outputs[0].pcm), timeout=1500)
    finally:
        monkeypatch.setattr(
            QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
        )
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)


def test_application_close_unwinds_inspector_audition_and_results_cleanup(
    qtbot: QtBot, tmp_path: Path
) -> None:
    proposal = setup_repair(tmp_path)
    original = proposal.context.original
    result = replace(
        original,
        tracks=tuple(
            replace(track, comparison=PassComparison.MISMATCH)
            for track in original.tracks
        ),
    )
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    results = EngineResultsDialog(
        result,
        window,
        plan=proposal.context.plan,
        playback=window.controller.playback.service,
    )
    window.show_dialog(results)
    try:
        qtbot.mouseClick(results.errors_button, Qt.MouseButton.LeftButton)
        audition = window.active_dialog
        assert isinstance(audition, AuditionDialog)
        qtbot.mouseClick(audition.inspect_button, Qt.MouseButton.LeftButton)
        inspector = window.active_dialog
        assert isinstance(inspector, EditorWindow)
        qtbot.waitUntil(lambda: inspector.document is not None and not inspector.busy)
        assert proposal.context.source.path.exists()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)
        qtbot.waitUntil(lambda: not proposal.context.source.path.exists(), timeout=1500)
    finally:
        if proposal.context.source.path.exists():
            results.reject()
            qtbot.waitUntil(lambda: not results.busy)


def test_editor_play_pause_resume_stop_and_cancelled_preview(
    editor: EditorWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert editor.document is not None
    document = editor.document
    original = document.snapshot
    outputs: list[Output] = []

    def factory() -> Output:
        output = Output()
        output.stalled = True
        outputs.append(output)
        return output

    editor.playback._worker.factory = factory
    editor.start.setValue(100)
    editor.end.setValue(1100)
    qtbot.mouseClick(editor.transport.play_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: bool(outputs))
    qtbot.mouseClick(editor.transport.play_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: editor.playback.state == PlaybackState.PAUSED)
    assert editor.transport.play_button.isEnabled()
    assert editor.transport.stop_button.isEnabled()
    qtbot.mouseClick(editor.transport.play_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: len(outputs) == 2)
    outputs[-1].stalled = False
    qtbot.waitUntil(lambda: not editor.playback.busy)
    assert bytes(outputs[-1].pcm) == original.read(100, 1000, CancellationToken())

    began = Event()
    delay = Event()

    def delayed(
        _source: AudioSnapshot,
        _region: SampleRange,
        _effect: Effect,
        cancel: CancellationToken,
    ) -> Iterator[bytes]:
        began.set()
        while not cancel.cancelled:
            delay.wait(0.001)
        cancel.check()
        yield b""

    monkeypatch.setattr("openaudiocopy.ui.editor.commands.render_effect", delayed)
    action(editor, "Reverse").trigger()
    qtbot.waitUntil(began.is_set)
    qtbot.mouseClick(editor.cancel_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: not editor.runner.busy)
    assert editor.preview is None
    assert document.snapshot is original
    assert not document.modified


def test_process_menu_example_uses_configured_working_folder(
    qtbot: QtBot, tmp_path: Path
) -> None:
    working = tmp_path / "working"
    assert not working.exists()
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "editor/general/temporary_path": str(working),
            "editor/general/follow_playback": False,
        }
    )
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.show()
    window.menus.actions["process_wav"].trigger()
    assert window.active_dialog is None
    dialog = window.document_windows[0]
    assert isinstance(dialog, EditorWindow)
    assert not dialog.follow_playback
    action(dialog, "Open example audio").trigger()
    qtbot.waitUntil(lambda: dialog.document is not None and not dialog.busy)
    assert dialog.document is not None
    assert dialog.document.snapshot.frames == 12 * 44100
    assert dialog.document.storage.path.parent.parent == working
    path = dialog.document.storage.path
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible())
    assert not path.exists()


def test_compare_inspector_menu_preserves_inputs_and_parent_result(
    source: Path, qtbot: QtBot, tmp_path: Path
) -> None:
    second = tmp_path / "second.wav"
    second.write_bytes(source.read_bytes())
    with second.open("r+b") as stream:
        stream.seek(44 + 1000 * 4)
        stream.write(struct.pack("<hh", 7, 8))
    originals = source.read_bytes(), second.read_bytes()
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    comparison = CompareAudioDialog(
        source, second, window.controller.playback.service, window
    )
    window.show_dialog(comparison)
    qtbot.waitUntil(lambda: comparison.comparison is not None and not comparison.busy)
    result = comparison.comparison
    qtbot.mouseClick(comparison.inspect_button, Qt.MouseButton.LeftButton)
    inspector = window.active_dialog
    assert isinstance(inspector, ComparisonInspector)
    qtbot.waitUntil(lambda: inspector.documents is not None and not inspector.busy)
    assert inspector.views[0].canvas.selection == (1000, 1001)
    assert inspector.views[1].canvas.selection == (1000, 1001)
    inspector.reject()
    qtbot.waitUntil(lambda: window.active_dialog is comparison)
    assert comparison.comparison is result
    assert (source.read_bytes(), second.read_bytes()) == originals
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible())
