import gc
from pathlib import Path

from pytestqt.qtbot import QtBot
from support.playback_ui import close, window_for
from support.writing import wave_file

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.application.writing.storage import load_project, save_project
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.ui.writing.window import WritingWindow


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


def test_removing_track_releases_its_unused_source(
    qtbot: QtBot, tmp_path: Path
) -> None:
    removed = tmp_path / "removed.wav"
    kept = tmp_path / "kept.wav"
    for source in (removed, kept):
        wave_file(source, 300 * 588)

    cancel = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    window = WritingWindow(service)
    qtbot.addWidget(window)
    window.set_project(open_files((removed, kept), cancel))
    window.table.selectRow(0)
    window.remove.click()

    opened = window.current_project()
    assert len(opened.project.tracks) == 1
    saved = tmp_path / "disc.oacdisc"
    save_project(opened, saved, cancel)
    removed.unlink()

    result = service.write(
        opened,
        backend.media,
        WriteOptions(),
        cancel,
        lambda _: None,
    )
    assert result.written, result.error
    assert result.verification_status == "Matched"
    assert load_project(saved, cancel).project == opened.project


def test_virtual_reports_survive_releasing_the_recorder(tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    wave_file(source, 300 * 588)
    cancel = CancellationToken()
    backend = VirtualWriter(tmp_path / "virtual-workspace" / "writing")
    service = WritingService(
        backend,
        backend.root / "jobs",
        backend.load,
        backend.reserve,
    )
    result = service.write(
        open_files((source,), cancel),
        backend.media,
        WriteOptions(),
        cancel,
        lambda _: None,
    )
    assert result.written and result.verification_status == "Matched"
    assert result.report is not None and result.report.is_file()

    del service, backend
    gc.collect()

    assert result.report.is_file()
