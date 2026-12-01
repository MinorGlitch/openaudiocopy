"""Possible Errors opens a repair preview without altering the extracted files."""

import struct
import subprocess
import wave
from pathlib import Path

import pytest
from openaudiocopy_flac import executable
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot
from support.playback import player, region
from support.windows import record_finished

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.playback.audition import Audition
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.audition import AuditionDialog


def audio_file(root: Path, compressed: bool) -> tuple[Path, bytes, bytes]:
    clean = [(100 + index, -200 - index) for index in range(1200)]
    damaged = list(clean)
    damaged[587] = (32767, damaged[587][1])
    damaged[700] = (damaged[700][0], -32768)
    expected = b"".join(struct.pack("<hh", *sample) for sample in clean)
    pcm = b"".join(struct.pack("<hh", *sample) for sample in damaged)
    path = root / "extracted.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    if compressed:
        destination = path.with_suffix(".flac")
        subprocess.run(
            [str(executable()), "--silent", "-o", str(destination), str(path)],
            check=True,
            capture_output=True,
        )
        path = destination
    return path, pcm, expected


@pytest.mark.parametrize("compressed", (False, True))
def test_glitch_removal_previews_selected_audio_and_requires_a_separate_output(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compressed: bool,
) -> None:
    path, original_pcm, expected_pcm = audio_file(tmp_path, compressed)
    original_file = path.read_bytes()
    log = tmp_path / "extraction.log"
    log.write_bytes(b"Original extraction Test / Copy results\r\n")
    original_log = log.read_bytes()
    selected = region(400, 900)
    choice = Audition(1, path, region(0, 1200), (selected,))
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Discard,
    )

    with player(qtbot) as (service, _outputs):
        dialog = AuditionDialog((choice,), service)
        qtbot.addWidget(dialog)
        dialog.show()
        root = dialog.positions.topLevelItem(0)
        assert root is not None
        child = root.child(0)
        assert child is not None
        dialog.positions.setCurrentItem(child)
        dialog.glitch_button.click()
        editor = dialog.findChild(EditorWindow)
        assert editor is not None
        editor_finished = record_finished(editor)
        qtbot.waitUntil(
            lambda: editor.preview is not None and not editor.busy,
            timeout=15000,
        )
        doc = editor.document
        assert doc is not None
        assert not editor.read_only
        assert editor.windowModality() == Qt.WindowModality.ApplicationModal
        assert doc.path is None and doc.protected_source == path.resolve()
        assert editor.selected_region() == selected
        assert doc.snapshot.read(0, 1200, CancellationToken()) == original_pcm
        preview = editor.preview
        assert preview is not None
        assert preview.label == "Glitch Removal"
        assert preview.after.read(0, 1200, CancellationToken()) == expected_pcm

        editor.commands.apply_preview()
        qtbot.waitUntil(lambda: not editor.busy)
        assert doc.modified
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *_args: (str(path), "")
        )
        editor.save_file()
        assert not editor.runner.busy
        assert "different name" in editor.status.text()
        assert path.read_bytes() == original_file

        destination = tmp_path / "edited.wav"
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "")
        )
        editor.save_file()
        qtbot.waitUntil(lambda: not editor.runner.busy, timeout=10000)
        assert not doc.modified
        with wave.open(str(destination), "rb") as stream:
            assert stream.readframes(1200) == expected_pcm
        assert path.read_bytes() == original_file
        assert log.read_bytes() == original_log

        editor.reject()
        qtbot.waitUntil(lambda: bool(editor_finished), timeout=10000)
        dialog.accept()


@pytest.mark.parametrize("compressed", (False, True))
@pytest.mark.parametrize("bounds", ((400, 900), (50, 900), (60, 60)))
def test_stale_or_empty_repair_range_does_not_create_a_preview(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compressed: bool,
    bounds: tuple[int, int],
) -> None:
    samples = [(100 + index, -200 - index) for index in range(120)]
    samples[50] = (32767, samples[50][1])
    pcm = b"".join(struct.pack("<hh", *sample) for sample in samples)
    path = tmp_path / "shortened.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)
    if compressed:
        destination = path.with_suffix(".flac")
        subprocess.run(
            [str(executable()), "--silent", "-o", str(destination), str(path)],
            check=True,
            capture_output=True,
        )
        path = destination
    original = path.read_bytes()
    choice = Audition(1, path, region(0, 1200), (region(*bounds),))
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
    )

    with player(qtbot) as (service, _outputs):
        dialog = AuditionDialog((choice,), service)
        qtbot.addWidget(dialog)
        dialog.show()
        root = dialog.positions.topLevelItem(0)
        assert root is not None
        child = root.child(0)
        assert child is not None
        dialog.positions.setCurrentItem(child)
        dialog.glitch_button.click()
        editor = dialog.findChild(EditorWindow)
        assert editor is not None
        editor_finished = record_finished(editor)
        try:
            qtbot.waitUntil(
                lambda: editor.document is not None and not editor.busy,
                timeout=15000,
            )
            assert editor.preview is None
            assert "range" in editor.status.text().lower()
            assert editor.document is not None
            assert editor.document.snapshot.read(0, 120, CancellationToken()) == pcm
            assert path.read_bytes() == original
        finally:
            editor.reject()
            qtbot.waitUntil(lambda: bool(editor_finished), timeout=10000)
            dialog.accept()


def test_nested_glitch_editor_can_cancel_application_shutdown(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path, _, _ = audio_file(tmp_path, False)
    choice = Audition(1, path, region(0, 1200), (region(400, 900),))
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    audition = AuditionDialog((choice,), window.controller.playback.service, window)
    window.show_dialog(audition)
    audition.glitch_button.click()
    editor = window.active_dialog
    assert isinstance(editor, EditorWindow)
    qtbot.waitUntil(lambda: editor.preview is not None and not editor.busy)
    editor.commands.apply_preview()
    qtbot.waitUntil(lambda: not editor.busy)
    prompts: list[str] = []

    def cancel(
        _parent: object, title: str, *_args: object
    ) -> QMessageBox.StandardButton:
        prompts.append(title)
        return QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(QMessageBox, "question", cancel)
    try:
        assert not window.close()
        qtbot.wait(260)
        assert prompts == ["Unsaved Audio"]
        assert not window.closing
        assert not window._close_retry.isActive()
        assert window.isVisible() and editor.isVisible()
        assert window.active_dialog is editor
        assert editor.document is not None and editor.document.modified
    finally:
        monkeypatch.setattr(
            QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
        )
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)
