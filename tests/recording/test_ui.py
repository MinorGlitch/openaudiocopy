import struct
from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QByteArray, QObject, Qt, Signal
from PySide6.QtMultimedia import QAudioFormat, QtAudio
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot
from support.playback_ui import close, window_for
from support.recording import read

from openaudiocopy.core.models.pcm import CD_PCM, PcmFormat
from openaudiocopy.core.recording.model import InputDevice, RecordingState
from openaudiocopy.recording import qt_input
from openaudiocopy.recording.files import RecordingFile
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.workflows.convert_audio import ConvertAudioDialog
from openaudiocopy.ui.workflows.record_audio import RecordingWindow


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


def test_input_options_are_separate_from_measured_recording_controls(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.execute("record_wav")
        recorder = window.document_windows[-1]
        assert isinstance(recorder, RecordingWindow)
        assert not recorder.options_dialog.isVisible()
        assert not recorder.input.isVisible()
        assert recorder.time.isVisible() and recorder.space.isVisible()
        assert not recorder.peak.isEnabled()

        recorder.options_button.click()
        assert recorder.input.isVisible()
        recorder.options_dialog.reject()
        path = tmp_path / "recorded.wav"
        recorder.filename.setText(str(path))
        recorder.record.click()
        qtbot.waitUntil(lambda: recorder.service.status.frames > 2000)
        recorder.stop.click()
        qtbot.waitUntil(lambda: not recorder.busy and recorder.peak.isEnabled())
        original = path.read_bytes()
        recorder.peak.click()
        qtbot.waitUntil(lambda: not recorder.analysis.busy)
        assert recorder.peak_value.text() == "-6.07 dBFS / -8.17 dBFS"
        assert path.read_bytes() == original
    finally:
        close(qtbot, window)


def test_space_measurement_runs_off_ui_thread_and_close_waits(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.ui.workflows import record_audio

    window, _ = window_for(qtbot, tmp_path)
    entered, release = Event(), Event()
    threads = []

    def usage(_: Path) -> SimpleNamespace:
        threads.append(get_ident())
        entered.set()
        assert release.wait(5)
        return SimpleNamespace(free=1764000)

    monkeypatch.setattr(record_audio, "disk_usage", usage)
    try:
        recorder = RecordingWindow(window.controller)
        window.show_document_window(recorder)
        recorder.filename.setText(str(tmp_path / "recorded.wav"))
        recorder._refresh_space()
        qtbot.waitUntil(entered.is_set)
        assert len(threads) == 1
        assert threads[0] != get_ident()
        recorder.reject()
        assert recorder in window.document_windows
        release.set()
        qtbot.waitUntil(lambda: recorder not in window.document_windows)
    finally:
        release.set()
        close(qtbot, window)


def test_loop_setup_opens_before_input_starts(qtbot: QtBot, tmp_path: Path) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.execute("loop_record")
        recorder = window.document_windows[-1]
        assert isinstance(recorder, RecordingWindow)
        qtbot.waitUntil(recorder.options_dialog.isVisible)
        assert recorder.history.isVisible()
        assert not recorder.service.busy
        recorder.options_dialog.reject()
        assert recorder.isVisible() and not recorder.isModal()
    finally:
        close(qtbot, window)


class Device:
    def id(self) -> QByteArray:
        return QByteArray(b"selected-input")

    def isFormatSupported(self, format: QAudioFormat) -> bool:
        return format.sampleRate() in (44100, 96000)


class Media(QObject):
    audioInputsChanged = Signal()
    available = [Device()]

    @staticmethod
    def audioInputs() -> list[Device]:
        return Media.available


class Source(QObject):
    stateChanged = Signal(object)
    current: Source | None = None

    def __init__(self, device: Device, format: QAudioFormat) -> None:
        super().__init__()
        self.requested = format
        self.data = bytearray(b"\x00\x01\x02\x03\x04\x05\x06\x07")
        self.closed = False
        Source.current = self

    def setBufferFrameCount(self, count: int) -> None:
        self.capacity = count

    def setVolume(self, value: float) -> None:
        self.volume = value

    def start(self) -> Source:
        self.stateChanged.emit(QtAudio.State.ActiveState)
        return self

    def format(self) -> QAudioFormat:
        return self.requested

    def error(self) -> QtAudio.Error:
        return QtAudio.Error.NoError

    def bytesAvailable(self) -> int:
        return len(self.data)

    def read(self, count: int) -> QByteArray:
        block = bytes(self.data[:count])
        del self.data[:count]
        return QByteArray(block)

    def stop(self) -> None:
        self.closed = True
        self.stateChanged.emit(QtAudio.State.StoppedState)


@pytest.fixture
def native(monkeypatch: pytest.MonkeyPatch) -> qt_input.QtPcmInput:
    monkeypatch.setattr(qt_input, "QMediaDevices", Media)
    monkeypatch.setattr(qt_input, "QAudioSource", Source)
    monkeypatch.setattr(Media, "available", [Device()])
    return qt_input.QtPcmInput()


def test_native_exact_format_partial_buffers_and_clean_close(
    qapp: QApplication, native: qt_input.QtPcmInput
) -> None:
    native.open(b"selected-input".hex(), PcmFormat(96000, 1, 32))
    source = Source.current
    assert source is not None
    assert source.requested.channelCount() == 1
    assert source.requested.sampleFormat() == QAudioFormat.SampleFormat.Int32
    assert source.capacity == 48000
    assert source.volume == 1.0
    assert native.read(3) + native.read(32768) == bytes(range(8))
    assert native.read(32768) == b""
    native.close()
    assert source.closed
    assert native._error == ""


def test_native_overflow_cannot_be_erased_by_active_state(
    qapp: QApplication, native: qt_input.QtPcmInput
) -> None:
    native.open(b"selected-input".hex(), CD_PCM)
    source = Source.current
    assert source is not None
    source.stateChanged.emit(QtAudio.State.IdleState)
    source.stateChanged.emit(QtAudio.State.ActiveState)
    with pytest.raises(OSError, match="audio was lost"):
        native.read(100)
    native.close()


def test_native_removed_input_does_not_fall_back_to_another(
    qapp: QApplication, native: qt_input.QtPcmInput
) -> None:
    native.open(b"selected-input".hex(), CD_PCM)
    Media.available = []
    assert native.media is not None
    native.media.audioInputsChanged.emit()
    with pytest.raises(OSError, match="disconnected"):
        native.read(100)
    native.close()
    with pytest.raises(ValueError, match="unavailable"):
        qt_input.QtPcmInput().open("unknown", CD_PCM)


def test_permission_denial_does_not_open_input(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    opened = []
    monkeypatch.setattr(
        QApplication, "checkPermission", lambda *_: Qt.PermissionStatus.Denied
    )
    monkeypatch.setattr(qt_input.QtPcmInput, "open", lambda *_: opened.append(True))
    try:
        recorder = RecordingWindow(window.controller)
        window.show_document_window(recorder)
        recorder.virtual = False
        recorder.filename.setText(str(tmp_path / "denied.wav"))
        recorder.record.click()
        assert not recorder.busy
        assert "Allow microphone" in recorder.status.text()
        assert not opened
        assert not (tmp_path / "denied.wav").exists()
    finally:
        close(qtbot, window)


def test_permission_callback_after_close_cannot_start_recording(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    callbacks = []
    monkeypatch.setattr(
        QApplication, "checkPermission", lambda *_: Qt.PermissionStatus.Undetermined
    )
    monkeypatch.setattr(
        QApplication, "requestPermission", lambda *args: callbacks.append(args[-1])
    )
    try:
        recorder = RecordingWindow(window.controller)
        # Keep the C++ object alive to deliberately deliver the stale callback.
        recorder.show()
        recorder.virtual = False
        recorder.filename.setText(str(tmp_path / "closed.wav"))
        recorder.record.click()
        assert callbacks
        recorder.reject()

        class Granted:
            def status(self) -> Qt.PermissionStatus:
                return Qt.PermissionStatus.Granted

        callbacks[0](Granted())
        assert not recorder.service.busy
        assert not (tmp_path / "closed.wav").exists()
        recorder.deleteLater()
    finally:
        close(qtbot, window)


def test_other_recording_command_changes_idle_mode_and_preserves_active_input(
    qtbot: QtBot,
    tmp_path: Path,
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.execute("record_wav")
        first = window.document_windows[-1]
        assert isinstance(first, RecordingWindow)
        assert not first.loop
        window.controller.execute("loop_record")
        recorder = window.document_windows[-1]
        assert isinstance(recorder, RecordingWindow)
        assert recorder is not first and recorder.loop
        assert len(window.document_windows) == 1
        recorder.filename.setText(str(tmp_path / "loop.wav"))
        recorder.arm.click()
        qtbot.waitUntil(lambda: recorder.service.status.history_frames > 100)
        window.controller.execute("record_wav")
        assert window.document_windows == [recorder]
        assert recorder.service.busy
        assert recorder.loop
        assert "Stop the current input" in recorder.status.text()
        recorder.stop.click()
        qtbot.waitUntil(lambda: not recorder.busy)
        window.controller.execute("record_wav")
        ordinary = window.document_windows[-1]
        assert isinstance(ordinary, RecordingWindow)
        assert not ordinary.loop
    finally:
        close(qtbot, window)


def test_failed_monitor_unchecks_listen_without_stopping_recording(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.playback.qt_output import QtPcmOutput

    def fail(*_args: object) -> None:
        raise OSError("Test output unavailable")

    monkeypatch.setattr(QtPcmOutput, "open", fail)
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.execute("record_wav")
        recorder = window.document_windows[-1]
        assert isinstance(recorder, RecordingWindow)
        recorder.filename.setText(str(tmp_path / "capture.wav"))
        recorder.listen.setChecked(True)
        recorder.record.click()
        qtbot.waitUntil(lambda: not recorder.listen.isChecked())
        qtbot.waitUntil(lambda: recorder.service.status.frames > 1000)
        assert recorder.service.busy
        recorder.stop.click()
        qtbot.waitUntil(lambda: not recorder.busy)
        assert recorder.service.status.path == tmp_path / "capture.wav"
        assert not recorder.service.status.error
    finally:
        close(qtbot, window)
