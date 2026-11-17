import shutil
import struct
import wave
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from playback.test_playback import Output
from PySide6.QtGui import QAction, QImage
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget
from pytestqt.qtbot import QtBot

from openaudiocopy.application.editor import files as editor_files
from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.files import Progress
from openaudiocopy.application.editor.opening import ConversionOffer
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.effects import Reverse
from openaudiocopy.core.playback.model import PlaybackState
from openaudiocopy.outputs.replacement import file_sha256
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.editor import canvas_export
from openaudiocopy.ui.editor import opening as editor_opening
from openaudiocopy.ui.editor.canvas_export import CanvasExport
from openaudiocopy.ui.editor.canvas_marks import CanvasMark
from openaudiocopy.ui.editor.window import EditorWindow


@pytest.fixture
def sound_file(tmp_path: Path) -> Path:
    path = tmp_path / "audio.wav"
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(b"".join(struct.pack("<hh", i, -i) for i in range(16000)))
    return path


@pytest.fixture
def editor(
    qtbot: QtBot, sound_file: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[EditorWindow]:
    output = Output()
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
    )
    service = PlaybackService(output_factory=lambda: output)
    dialog = EditorWindow(sound_file, service)

    def close(_widget: QWidget) -> None:
        dialog.reject()
        qtbot.waitUntil(lambda: dialog._dismissed, timeout=10000)
        qtbot.waitUntil(service.shutdown, timeout=10000)

    qtbot.addWidget(dialog, before_close_func=close)
    dialog.show()
    qtbot.waitUntil(
        lambda: dialog.document is not None and not dialog.busy, timeout=10000
    )
    yield dialog


def test_pop_settings_run_in_worker_and_results_do_not_move_the_canvas(
    editor: EditorWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.core.editor.effects import Pop
    from openaudiocopy.core.models.units import SampleRange
    from openaudiocopy.core.spectral.model import AudioSamples

    from .effect_helpers import region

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
    qtbot.waitUntil(lambda: editor._dismissed)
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
    from openaudiocopy.core.editor.effects import DC

    from .effect_helpers import region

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
    assert not editor._dismissed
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
    qtbot.waitUntil(lambda: editor._dismissed)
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
    qtbot.waitUntil(lambda: editor._dismissed)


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
    qtbot.waitUntil(lambda: dialog._dismissed, timeout=10000)
    qtbot.waitUntil(service.shutdown, timeout=10000)
