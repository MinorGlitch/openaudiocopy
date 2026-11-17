from pathlib import Path

from playback.test_ui import close, window_for
from pytestqt.qtbot import QtBot

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.ui.writing.window import WritingWindow

from .test_preparation import wave_file


def test_writing_command_uses_virtual_backend_in_document_window(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.execute("write_disc")
        writer = window.document_windows[-1]
        assert isinstance(writer, WritingWindow)
        assert not writer.isModal()
        qtbot.waitUntil(lambda: not writer.busy and writer.media is not None)
        path = tmp_path / "test.wav"
        wave_file(path, 300 * 588)
        writer.set_project(open_files((path,), CancellationToken()))
        assert writer.write.isEnabled()
        writer.write.click()
        qtbot.waitUntil(lambda: writer.last_result is not None, timeout=15000)
        result = writer.last_result
        assert result is not None and result.written
        assert result.verification_status == "Matched"
        assert writer.status.text().startswith("Written\nRead-back: Matched")
        assert not writer.write.isEnabled()
        writer.reject()
        qtbot.waitUntil(lambda: writer not in window.document_windows)
    finally:
        close(qtbot, window)
