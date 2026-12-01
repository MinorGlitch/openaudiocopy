import shutil
import struct
import wave
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QImage
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget
from pytestqt.qtbot import QtBot
from support.ctdb_repair import setup_repair
from support.editor import action
from support.playback import Output
from support.windows import record_finished

from openaudiocopy.application.editor import files as editor_files
from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.files import Progress
from openaudiocopy.application.editor.opening import ConversionOffer
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.editor.effects import Effect, Reverse
from openaudiocopy.core.jobs.model import PassComparison
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.playback.model import PlaybackState
from openaudiocopy.outputs.replacement import file_sha256
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.editor import canvas_export
from openaudiocopy.ui.editor import opening as editor_opening
from openaudiocopy.ui.editor.canvas_export import CanvasExport
from openaudiocopy.ui.editor.canvas_marks import CanvasMark
from openaudiocopy.ui.editor.inspection import ComparisonInspector
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.audition import AuditionDialog
from openaudiocopy.ui.workflows.compare_audio import CompareAudioDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


def test_pop_settings_run_in_worker_and_results_do_not_move_the_canvas(
    editor: EditorWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor_finished = record_finished(editor)
    from support.editor import region

    from openaudiocopy.core.editor.effects import Pop
    from openaudiocopy.core.spectral.model import AudioSamples

    main_thread = get_ident()
    observed = []
    pops = (Pop(region(100, 108), 0), Pop(region(400, 420), 1))

    def find(
        source: AudioSamples,
        selected: SampleRange,
        cancel: CancellationToken,
        *,
        sensitivity_db: float,
        maximum_frames: int,
        channels: int,
    ) -> tuple[Pop, ...]:
        cancel.check()
        observed.append(
            (get_ident(), selected, sensitivity_db, maximum_frames, channels)
        )
        assert source.frames == 16000
        return pops

    monkeypatch.setattr("openaudiocopy.ui.editor.commands.find_pops", find)
    monkeypatch.setattr(
        "openaudiocopy.ui.editor.commands.choose_pop_settings",
        lambda _parent: (9.25, 384),
    )
    editor.select(50, 500)
    editor.channels.setCurrentIndex(2)
    viewport = (editor.view.canvas.first, editor.view.canvas.end)
    editor.commands.find_pops()
    qtbot.waitUntil(lambda: not editor.busy and editor.commands.pop_results is not None)

    assert observed == [(observed[0][0], region(50, 500), 9.25, 384, 2)]
    assert observed[0][0] != main_thread
    assert editor.view.canvas.selection == (50, 500)
    assert (editor.view.canvas.first, editor.view.canvas.end) == viewport
    results = editor.commands.pop_results
    assert results is not None and results.isVisible() and not results.isModal()
    assert editor.pop_model.results == pops

    editor.reject()
    qtbot.waitUntil(lambda: bool(editor_finished))
    assert not results.isVisible()


def test_cancelled_settings_do_not_edit_or_start_analysis(
    editor: EditorWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = editor.document
    assert document is not None
    original = document.snapshot
    monkeypatch.setattr(
        "openaudiocopy.ui.editor.commands.choose_silence", lambda _parent: None
    )
    monkeypatch.setattr(
        "openaudiocopy.ui.editor.commands.choose_pop_settings", lambda _parent: None
    )
    editor.commands.insert_silence()
    editor.commands.find_pops()
    assert not editor.runner.busy
    assert document.snapshot is original
    assert not document.modified


def test_insert_silence_uses_exact_samples(
    editor: EditorWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = editor.document
    assert document is not None
    editor.select(10, 10)
    monkeypatch.setattr(
        "openaudiocopy.ui.editor.commands.choose_silence", lambda _parent: 37
    )
    editor.commands.insert_silence()
    assert document.snapshot.frames == 16037
    assert document.snapshot.read(10, 37, CancellationToken()) == bytes(37 * 4)
    assert document.snapshot.read(47, 1, CancellationToken()) == struct.pack(
        "<hh", 10, -10
    )
    assert editor.view.canvas.selection == (10, 47)


@pytest.mark.parametrize("file_scope", [False, True])
def test_effect_menus_distinguish_file_and_selection(
    editor: EditorWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    file_scope: bool,
) -> None:
    from support.editor import region

    from openaudiocopy.core.editor.effects import DC

    editor.select(10, 20)
    effect = DC(left=100, right=-100) if file_scope else Reverse()
    monkeypatch.setattr(
        "openaudiocopy.ui.editor.commands.choose_effect", lambda *_: effect
    )
    caption = "Correct DC Offset…" if file_scope else "Reverse"
    action = next(
        action for action in editor.findChildren(QAction) if action.text() == caption
    )
    action.trigger()
    qtbot.waitUntil(lambda: editor.preview is not None and not editor.busy)
    expected_region = region(0, 16000) if file_scope else region(10, 20)
    assert editor._operation_region == expected_region
    assert editor.preview is not None
    before = editor.preview.before
    after = editor.preview.after
    token = CancellationToken()
    if file_scope:
        assert before.read(0, 1, token) == bytes(4)
        assert after.read(0, 1, token) == struct.pack("<hh", 100, -100)
        assert after.read(15999, 1, token) == struct.pack("<hh", 16099, -16099)
    else:
        assert after.read(0, 10, token) == before.read(0, 10, token)
        assert after.read(10, 1, token) == struct.pack("<hh", 19, -19)
        assert after.read(20, 15980, token) == before.read(20, 15980, token)


@pytest.fixture
def high_resolution_file(tmp_path: Path) -> Path:
    path = tmp_path / "high resolution.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 3, 96000, 0, "NONE", ""))
        stream.writeframes(bytes(96000 * 6))
    return path


def test_conversion_is_explicit_and_cancel_keeps_the_open_document(
    editor: EditorWindow,
    high_resolution_file: Path,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = editor.document
    confirmations = []

    def decline(
        _parent: QWidget, offer: ConversionOffer, respond: Callable[[bool], None]
    ) -> None:
        confirmations.append(offer)
        respond(False)

    monkeypatch.setattr(editor_opening, "confirm_conversion", decline)
    editor.load(high_resolution_file)
    qtbot.waitUntil(lambda: bool(confirmations) and not editor.busy)
    assert editor.document is original
    assert "cancelled" in editor.status.text()


def test_confirmed_conversion_runs_in_worker_and_save_protects_original(
    editor: EditorWindow,
    high_resolution_file: Path,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = editor.document
    source_bytes = high_resolution_file.read_bytes()
    main_thread = get_ident()
    confirmation_threads, conversion_threads = [], []
    convert = editor_opening.convert_document

    def confirm(
        _parent: QWidget, _offer: ConversionOffer, respond: Callable[[bool], None]
    ) -> None:
        confirmation_threads.append(get_ident())
        respond(True)

    def checked_convert(
        offer: ConversionOffer,
        cancel: CancellationToken,
        progress: Progress | None = None,
        *,
        working_directory: Path | None = None,
    ) -> AudioDocument:
        conversion_threads.append(get_ident())
        return convert(offer, cancel, progress, working_directory=working_directory)

    monkeypatch.setattr(editor_opening, "confirm_conversion", confirm)
    monkeypatch.setattr(editor_opening, "convert_document", checked_convert)
    editor.load(high_resolution_file)
    qtbot.waitUntil(lambda: editor.document is not original and not editor.busy)
    assert confirmation_threads == [main_thread]
    assert len(conversion_threads) == 1 and conversion_threads[0] != main_thread
    doc = editor.document
    assert doc is not None and doc.modified and doc.path is None
    assert doc.snapshot.frames == 44100
    assert "high resolution — CD quality" in editor.windowTitle()

    choices = []
    destination = high_resolution_file

    def choose(
        _parent: QWidget, _caption: str, suggested: str, _filters: str
    ) -> tuple[str, str]:
        choices.append(suggested)
        return str(destination), "WAV audio (*.wav)"

    monkeypatch.setattr(
        "openaudiocopy.ui.editor.saving.QFileDialog.getSaveFileName", choose
    )
    editor.save_file()
    assert not editor.runner.busy
    assert "different name" in editor.status.text()
    assert doc.path is None and doc.modified

    destination = high_resolution_file.with_name("converted.wav")
    editor.save_file()
    qtbot.waitUntil(lambda: doc.path == destination and not editor.runner.busy)
    assert not doc.modified
    assert all(
        Path(value).name == "high resolution - CD quality.flac" for value in choices
    )
    assert high_resolution_file.read_bytes() == source_bytes
    with wave.open(str(destination), "rb") as audio:
        assert (audio.getframerate(), audio.getsampwidth(), audio.getnchannels()) == (
            44100,
            2,
            2,
        )


def test_cancelling_conversion_keeps_the_previous_document(
    editor: EditorWindow,
    high_resolution_file: Path,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = editor.document
    started = Event()

    def wait_for_cancel(
        _offer: ConversionOffer,
        cancel: CancellationToken,
        *_args: object,
        **_kwargs: object,
    ) -> AudioDocument:
        started.set()
        cancel.wait(5)
        cancel.check()
        raise AssertionError("Expected cancellation")

    monkeypatch.setattr(
        editor_opening,
        "confirm_conversion",
        lambda _parent, _offer, respond: respond(True),
    )
    monkeypatch.setattr(editor_opening, "convert_document", wait_for_cancel)
    editor.load(high_resolution_file)
    qtbot.waitUntil(started.is_set)
    assert editor.document is original
    editor.cancel_button.click()
    qtbot.waitUntil(lambda: not editor.busy)
    assert editor.document is original
    assert "cancelled" in editor.status.text()


def test_editor_selection_preview_undo_and_save(
    editor: EditorWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = editor.document
    assert doc is not None
    original = doc.snapshot.read(0, 16000, CancellationToken())
    editor.select(10, 15)
    monkeypatch.setattr(
        "openaudiocopy.ui.editor.commands.choose_effect", lambda *_args: Reverse()
    )
    editor.commands.effect("Reverse")
    qtbot.waitUntil(
        lambda: editor.preview is not None and not editor.busy, timeout=10000
    )
    assert doc.snapshot.read(0, 16000, CancellationToken()) == original
    assert editor.preview is not None
    expected = b"".join(struct.pack("<hh", i, -i) for i in (14, 13, 12, 11, 10))
    assert editor.preview.after.read(10, 5, CancellationToken()) == expected
    editor.commands.apply_preview()
    assert doc.modified
    editor.commands.undo()
    assert not doc.modified
    editor.commands.redo()
    editor.save_file()
    qtbot.waitUntil(lambda: not editor.runner.busy, timeout=10000)
    assert not doc.modified
    assert doc.path is not None
    with wave.open(str(doc.path), "rb") as stream:
        data = stream.readframes(16000)
    assert data == original[:40] + expected + original[60:]


@pytest.mark.parametrize("close_after_save", (False, True))
def test_published_save_survives_temporary_cleanup_failure(
    editor: EditorWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    close_after_save: bool,
) -> None:
    editor_finished = record_finished(editor)
    doc = editor.document
    assert doc is not None and doc.path is not None
    old_hash = doc.source_sha256
    editor.select(10, 20)
    editor.commands.delete()
    qtbot.waitUntil(lambda: not editor.busy)
    expected = doc.snapshot.read(0, doc.snapshot.frames, CancellationToken())
    cleanup_folders: list[Path] = []

    def cleanup(path: Path) -> None:
        cleanup_folders.append(path)
        raise PermissionError("Temporary folder is busy")

    with monkeypatch.context() as patch:
        patch.setattr(editor_files, "shutil", SimpleNamespace(rmtree=cleanup))
        if close_after_save:
            patch.setattr(
                QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Save
            )
            editor.reject()
        else:
            editor.save_file()
        qtbot.waitUntil(lambda: not editor.runner.busy)

    assert not doc.modified
    assert not editor_finished
    assert not editor._close_after_save
    assert doc.source_sha256 != old_hash
    assert doc.source_sha256 == file_sha256(doc.path, CancellationToken())
    assert "Saved and checked" in editor.status.text()
    assert "Could not remove temporary folder" in editor.status.text()
    with wave.open(str(doc.path), "rb") as stream:
        assert stream.readframes(doc.snapshot.frames) == expected

    editor.select(20, 30)
    editor.commands.delete()
    qtbot.waitUntil(lambda: not editor.busy)
    editor.save_file()
    qtbot.waitUntil(lambda: not editor.runner.busy)
    assert not doc.modified
    assert doc.source_sha256 == file_sha256(doc.path, CancellationToken())
    assert "Could not remove" not in editor.status.text()
    for folder in cleanup_folders:
        shutil.rmtree(folder)


@pytest.mark.parametrize("finish", ("complete", "stop", "pause"))
def test_close_releases_auditioned_temporary_audio(
    editor: EditorWindow, qtbot: QtBot, finish: str
) -> None:
    editor_finished = record_finished(editor)
    assert editor.document is not None
    working_audio = editor.document.storage.path
    editor.play()
    qtbot.waitUntil(lambda: editor.playback.state == PlaybackState.PLAYING)
    if finish == "stop":
        editor.stop()
    elif finish == "pause":
        editor.playback.pause()
    qtbot.waitUntil(lambda: not editor.playback.busy)
    if finish == "pause":
        assert editor.playback.source is editor.document.snapshot
    else:
        assert editor.playback.source is None
        assert editor.playback.playlist is None

    assert working_audio.is_file()
    editor.reject()
    qtbot.waitUntil(lambda: bool(editor_finished))
    assert editor.playback.source is None
    assert editor.playback.playlist is None
    assert not working_audio.exists()


@pytest.mark.parametrize("frequency", ("linear", "log", "mel"))
def test_spectrogram_export_contains_axes_and_sox_pixels(
    editor: EditorWindow, tmp_path: Path, qtbot: QtBot, frequency: str
) -> None:
    editor.view.frequency.setCurrentIndex(editor.view.frequency.findData(frequency))
    qtbot.waitUntil(lambda: not editor.view.busy)
    data = editor.view.canvas.data
    assert data is not None
    assert data.request.frequency == data.image.frequency_scale == frequency
    path = tmp_path / "spectrum.png"
    editor.view.canvas.export_image(path)
    assert path.is_file()
    from PySide6.QtGui import QImage

    image = QImage(str(path))
    assert image.width() == 1200
    assert image.height() == 720
    assert image.pixelColor(0, 0).name() == "#101010"


@pytest.mark.parametrize("mode", ("Waveform", "Spectrogram", "Both"))
@pytest.mark.parametrize("frequency", ("linear", "log", "mel"))
def test_copy_view_renders_selected_mode_in_worker_and_sets_clipboard_on_ui(
    editor: EditorWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    frequency: str,
) -> None:
    editor.view.frequency.setCurrentIndex(editor.view.frequency.findData(frequency))
    qtbot.waitUntil(lambda: not editor.view.busy)
    editor.view.mode.setCurrentIndex(editor.view.mode.findData(mode))
    editor.select(2000, 4000)
    marks = (CanvasMark(5000, 6000, "Possible pop", "pop", channels=1),)
    editor.view.canvas.set_marks(marks)
    ui_thread = get_ident()
    rendered: list[tuple[CanvasExport, int]] = []
    copied: list[tuple[QImage, int]] = []
    original_render = canvas_export.render_image

    def render(snapshot: CanvasExport, cancel: CancellationToken) -> QImage:
        rendered.append((snapshot, get_ident()))
        return original_render(snapshot, cancel)

    class Clipboard:
        def setImage(self, image: QImage) -> None:
            copied.append((image.copy(), get_ident()))

    monkeypatch.setattr(canvas_export, "render_image", render)
    monkeypatch.setattr(QApplication, "clipboard", Clipboard)
    action = next(
        action
        for action in editor.findChildren(QAction)
        if action.text() == "Copy view to clipboard"
    )
    action.trigger()
    qtbot.waitUntil(lambda: not editor.runner.busy)

    snapshot, render_thread = rendered[0]
    assert render_thread != ui_thread
    assert snapshot.mode == mode
    assert snapshot.data.request.frequency == frequency
    assert snapshot.data.image.frequency_scale == frequency
    assert (snapshot.first, snapshot.end) == (0, 16000)
    assert snapshot.selection == (2000, 4000)
    assert snapshot.marks == marks
    image, clipboard_thread = copied[0]
    assert clipboard_thread == ui_thread
    assert (image.width(), image.height()) == (1200, 720)
    assert image.pixelColor(0, 0).name() == "#101010"
    assert "copied to the clipboard" in editor.status.text()


def test_closing_during_copy_does_not_replace_clipboard(
    editor: EditorWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor_finished = record_finished(editor)
    started = Event()
    release = Event()

    def render(snapshot: CanvasExport, cancel: CancellationToken) -> QImage:
        started.set()
        assert release.wait(5)
        # The worker may finish just as close requests cancellation.
        return QImage(8, 8, QImage.Format.Format_RGB32)

    def unexpected_clipboard() -> None:
        raise AssertionError("A closing editor must leave the clipboard alone")

    monkeypatch.setattr(canvas_export, "render_image", render)
    monkeypatch.setattr(QApplication, "clipboard", unexpected_clipboard)
    editor.copy_view()
    qtbot.waitUntil(started.is_set)
    editor.reject()
    release.set()
    qtbot.waitUntil(lambda: bool(editor_finished))


def test_selection_zoom_and_stale_analysis(editor: EditorWindow, qtbot: QtBot) -> None:
    editor.select(100, 200)
    editor.view.show_selection()
    editor.view.set_range(300, 700)
    editor.view.set_range(900, 1400)
    qtbot.waitUntil(lambda: not editor.view.busy, timeout=10000)
    assert editor.view.canvas.data is not None
    assert editor.view.canvas.data.request.first == 900
    assert editor.view.canvas.data.request.end == 1400
    assert editor.view.canvas.selection == (100, 200)


def test_cut_paste_and_playback_use_current_audio(
    editor: EditorWindow, qtbot: QtBot
) -> None:
    doc = editor.document
    assert doc is not None
    editor.select(100, 200)
    editor.commands.copy(cut=True)
    assert doc.snapshot.frames == 15900
    editor.select(300, 300)
    editor.commands.paste()
    assert doc.snapshot.frames == 16000
    assert doc.snapshot.read(300, 100, CancellationToken()) == b"".join(
        struct.pack("<hh", i, -i) for i in range(100, 200)
    )
    editor.play()
    qtbot.waitUntil(lambda: editor.playback.source is doc.snapshot, timeout=10000)
    assert editor.playback.playlist is not None
    assert editor.playback.playlist.frames == 100
    editor.stop()
    qtbot.waitUntil(lambda: not editor.playback.busy, timeout=10000)


def test_readonly_inspector_has_no_edit_path(qtbot: QtBot, sound_file: Path) -> None:
    service = PlaybackService(output_factory=Output)
    dialog = EditorWindow(sound_file, service, read_only=True)
    dialog_finished = record_finished(dialog)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(
        lambda: dialog.document is not None and not dialog.busy, timeout=10000
    )
    assert not any(action.isEnabled() for action in dialog.edit_actions)
    assert dialog.document is not None
    original = dialog.document.snapshot
    dialog.select(1, 5)
    dialog.commands.delete()
    dialog.commands.effect("Reverse")
    assert dialog.document.snapshot is original
    dialog.reject()
    qtbot.waitUntil(lambda: bool(dialog_finished), timeout=10000)
    qtbot.waitUntil(service.shutdown, timeout=10000)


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
    dialog_finished = record_finished(dialog)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.document is not None and not dialog.busy)
    yield dialog
    dialog.reject()
    qtbot.waitUntil(lambda: bool(dialog_finished))
    qtbot.waitUntil(service.shutdown)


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
    # The example's 12 seconds of audio are synthesised sample by sample, which
    # alone takes about 2.5 s of CPU and longer on a busy machine.
    qtbot.waitUntil(
        lambda: dialog.document is not None and not dialog.busy, timeout=15000
    )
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
