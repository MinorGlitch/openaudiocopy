import struct
from pathlib import Path
from threading import Event, get_ident

import pytest
from playback.test_ui import close, window_for
from pytestqt.qtbot import QtBot

from openaudiocopy.core.models.pcm import PcmFormat
from openaudiocopy.core.recording.model import InputDevice, RecordingState
from openaudiocopy.recording.files import RecordingFile
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.workflows.convert_audio import ConvertAudioDialog
from openaudiocopy.ui.workflows.record_audio import RecordingWindow

from .test_session import read


@pytest.mark.parametrize("loop", [False, True])
def test_virtual_recording_editor_and_preset_encoding(
    qtbot: QtBot, tmp_path: Path, loop: bool
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.execute("loop_record" if loop else "record_wav")
        recorder = window.document_windows[-1]
        assert isinstance(recorder, RecordingWindow)
        assert not recorder.isModal()
        target = tmp_path / "recording.wav"
        recorder.filename.setText(str(target))
        if loop:
            assert not recorder.record.isEnabled()
            recorder.arm.click()
            qtbot.waitUntil(lambda: recorder.service.status.history_frames > 1000)
            qtbot.waitUntil(recorder.record.isEnabled)
        recorder.record.click()
        qtbot.waitUntil(lambda: recorder.service.status.frames > 3000)
        recorder.stop.click()
        qtbot.waitUntil(lambda: not recorder.busy and target.exists())
        qtbot.waitUntil(recorder.editor.isEnabled)
        count = recorder.service.status.frames
        expected = b"".join(
            struct.pack("<hh", (n % 200 - 100) * 163, (n % 317 - 158) * 81)
            for n in range(count)
        )
        assert read(target) == expected
        assert recorder.service.status.state == RecordingState.COMPLETE

        recorder.editor.click()
        editor = window.document_windows[-1]
        assert isinstance(editor, EditorWindow)
        qtbot.waitUntil(lambda: editor.document is not None and not editor.busy)
        assert editor.document is not None
        assert editor.document.snapshot.frames == count
        editor.reject()
        qtbot.waitUntil(lambda: editor not in window.document_windows)

        recorder.encode.click()
        converter = window.document_windows[-1]
        assert isinstance(converter, ConvertAudioDialog)
        qtbot.waitUntil(lambda: converter.plan is not None and not converter.busy)
        converter.start_button.click()
        qtbot.waitUntil(lambda: converter.conversion_result is not None, timeout=15000)
        assert converter.conversion_result is not None
        assert converter.conversion_result.status == "Completed"
        tasks = converter.conversion_result.tasks
        assert len(tasks) == 1
        assert tasks[0].request.destination.suffix == ".flac"
        assert tasks[0].request.destination.exists()
        assert read(target) == expected
        converter.reject()
    finally:
        close(qtbot, window)


def test_app_close_waits_for_recording_validation(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    entered, release = Event(), Event()
    original = RecordingFile.finish

    def blocked(file: RecordingFile) -> Path:
        entered.set()
        assert release.wait(5)
        return original(file)

    monkeypatch.setattr(RecordingFile, "finish", blocked)
    try:
        window.controller.execute("record_wav")
        recorder = window.document_windows[-1]
        assert isinstance(recorder, RecordingWindow)
        path = tmp_path / "closed.wav"
        recorder.filename.setText(str(path))
        recorder.record.click()
        qtbot.waitUntil(lambda: recorder.service.status.frames > 1000)
        window.close()
        qtbot.waitUntil(entered.is_set)
        assert window.isVisible()
        assert recorder in window.document_windows
    finally:
        release.set()
        close(qtbot, window)
    assert path.exists()
    assert not window.document_windows


def test_native_input_discovery_is_background_work_and_close_waits(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.recording import qt_input

    window, _ = window_for(qtbot, tmp_path)
    entered, release = Event(), Event()
    threads = []

    def discover() -> tuple[InputDevice, ...]:
        threads.append(get_ident())
        entered.set()
        assert release.wait(5)
        return (InputDevice("mock", "Mock input", (PcmFormat(48000, 1, 32),)),)

    monkeypatch.setattr(qt_input, "input_devices", discover)
    try:
        recorder = RecordingWindow(window.controller)
        window.show_document_window(recorder)
        recorder.virtual = False
        recorder._devices()
        qtbot.waitUntil(entered.is_set)
        assert threads[0] != get_ident()
        recorder.reject()
        assert recorder in window.document_windows
        release.set()
        qtbot.waitUntil(lambda: recorder not in window.document_windows)
    finally:
        release.set()
        close(qtbot, window)
