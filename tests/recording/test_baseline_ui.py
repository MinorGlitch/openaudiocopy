from pathlib import Path
from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from playback.test_ui import close, window_for
from pytestqt.qtbot import QtBot

from openaudiocopy.ui.workflows.record_audio import RecordingWindow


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
