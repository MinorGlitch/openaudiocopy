"""The EAC layout workflow edits one project before opening write controls."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot
from support.writing import wave_file, writer

from openaudiocopy.application.writing.project import open_cue, open_files
from openaudiocopy.core.control import CancellationToken


def test_layout_has_separate_sources_and_write_options(
    qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "track.wav"
    wave_file(path, 8 * 44100)
    window, backend = writer(qtbot, tmp_path)
    window.set_project(open_files((path,), CancellationToken()))
    assert window.windowTitle() == "CD Layout Editor"
    assert window.sources.rowCount() == 1
    assert window.overview.plan is not None
    assert not window.write_options.isVisible()
    assert not window.write_progress.isVisible()

    window.menu_actions["write"].trigger()
    assert window.write_options.isVisible()
    assert not window.busy and window.last_result is None and backend.media.blank
    assert window.write_options.required.text() == "00:08.00"
    window.write_options.reject()
    assert not window.busy and backend.media.blank

    window.write_layout.click()
    window.write.click()
    assert window.write_progress.isVisible()
    assert not window.write_options.isVisible()
    qtbot.waitUntil(lambda: not window.busy, timeout=15000)
    assert window.last_result is not None and window.last_result.written
    assert window.last_result.verification_status == "Matched"
    assert not window.write_progress.running
    assert not window.write_progress.isVisible()
    assert window.write_progress.result_prompt.isVisible()
    assert window.write_progress.result_prompt.text() == "Write successfully finished"
    assert "Read-back: Matched" in window.write_progress.result_prompt.detailedText()


def test_index_rows_graph_selection_and_removal_preserve_audio(
    qtbot: QtBot, tmp_path: Path
) -> None:
    path = tmp_path / "indexed.wav"
    wave_file(path, 10 * 44100)
    opened = open_files((path,), CancellationToken())
    track = replace(opened.project.tracks[0], index_one=150 * 588, indices=(450 * 588,))
    opened = replace(opened, project=replace(opened.project, tracks=(track,)))
    window, _ = writer(qtbot, tmp_path)
    window.set_project(opened)
    assert window._rows == [(0, 0), (0, 1), (0, 2)]
    qtbot.mouseClick(
        window.overview,
        Qt.MouseButton.LeftButton,
        pos=QPoint(window.overview.width() * 8 // 10, 20),
    )
    assert window.table.currentRow() == 2
    assert "Index: 02" in window.position.text()
    window.menu_actions["remove"].trigger()
    assert window.opened is not None
    result = window.opened.project.tracks[0]
    assert result.audio == track.audio and result.indices == ()
    window._select_index(0, 0)
    window.remove.click()
    assert window.opened is not None
    result = window.opened.project.tracks[0]
    assert result.audio == track.audio and result.index_one == 0


def test_save_and_edit_cue_use_the_same_layout(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "track.wav"
    wave_file(path, 8 * 44100)
    window, _ = writer(qtbot, tmp_path)
    window.set_project(open_files((path,), CancellationToken()))
    cue = tmp_path / "layout.cue"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(cue), ""))
    window.menu_actions["save_cue"].trigger()
    qtbot.waitUntil(lambda: not window.busy)
    assert cue.exists()
    assert (
        open_cue(cue, CancellationToken()).project == window.current_project().project
    )

    window.menu_actions["edit_cue"].trigger()
    qtbot.waitUntil(lambda: not window.busy and window.cue_editor is not None)
    editor = window.cue_editor
    assert editor is not None
    original = editor.editor.toPlainText()
    previous = window.opened
    editor.apply_requested.emit("This is not a CUE sheet")
    qtbot.waitUntil(lambda: not window.busy)
    assert editor.isVisible() and editor.error.text()
    assert window.opened is previous
    changed = original.replace("TRACK 01 AUDIO", 'TRACK 01 AUDIO\n    TITLE "Changed"')
    # Replace the existing TITLE declaration rather than adding a duplicate.
    lines = changed.splitlines()
    seen = False
    kept = []
    for line in lines:
        if line.strip().startswith("TRACK"):
            seen = True
        if seen and line.strip().startswith("TITLE") and '"Changed"' not in line:
            continue
        kept.append(line)
    editor.apply_requested.emit("\n".join(kept))
    qtbot.waitUntil(lambda: not window.busy)
    assert not editor.isVisible()
    assert window.opened is not None
    assert window.opened.project.tracks[0].title == "Changed"
    assert cue.read_text(encoding="utf-8-sig") == original


@pytest.mark.parametrize("mode", ["pregaps", "indices"])
def test_append_actions_reach_native_layout_operations(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    first, second = tmp_path / "first.wav", tmp_path / "second.wav"
    wave_file(first, 8 * 44100)
    wave_file(second, 8 * 44100)
    window, _ = writer(qtbot, tmp_path)
    window.set_project(open_files((first,), CancellationToken()))
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: ([str(second)], ""))
    window.menu_actions[f"append_{mode}"].trigger()
    qtbot.waitUntil(lambda: not window.busy)
    assert window.opened is not None
    tracks = window.opened.project.tracks
    if mode == "pregaps":
        assert len(tracks) == 2
        assert tracks[1].index_one == 150 * 588 and tracks[1].pregap == 0
    else:
        assert len(tracks) == 1
        assert tracks[0].indices == (8 * 44100,)
        assert tracks[0].frames == 16 * 44100


def test_dismissed_layout_does_not_inspect_from_queued_callback(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = writer(qtbot, tmp_path)
    window._recorders(())
    window.close()
    qtbot.wait(20)
    assert not window.busy and not window.isVisible()


def test_erase_finishes_its_progress_after_worker_completion(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = writer(qtbot, tmp_path)
    window.discover()
    qtbot.waitUntil(lambda: not window.busy and window.media is not None)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    window.erase.click()
    assert window.write_progress.running
    qtbot.waitUntil(lambda: not window.busy)
    assert not window.write_progress.running
    assert window.write_progress.progress.value() == 1000
    assert window.write_progress.status.text() == "CD-RW erased. Refresh to inspect it."

    # A write afterwards uses the full window again.
    window.write_progress.result_prompt.accept()
    window.write_progress.begin(compact=False)
    assert not window.write_progress.compact
    window.write_progress.finish("Finished", show_result=False)


def test_closing_during_write_does_not_open_a_late_result(
    qtbot: QtBot, tmp_path: Path
) -> None:
    source = tmp_path / "audio.wav"
    wave_file(source, 8 * 44100)
    window, _ = writer(qtbot, tmp_path)
    window.set_project(open_files((source,), CancellationToken()))
    window.write.click()
    assert window.busy
    window.close()
    qtbot.waitUntil(lambda: not window.busy and not window.isVisible())
    assert not window.write_progress.result_prompt.isVisible()


def test_virtual_media_changes_use_secondary_dialog(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from support.playback_ui import close, window_for

    from openaudiocopy.ui.writing.virtual import VirtualDiscDialog
    from openaudiocopy.ui.writing.window import WritingWindow

    main, _ = window_for(qtbot, tmp_path)
    try:
        main.controller.execute("write_disc")
        window = main.document_windows[-1]
        assert isinstance(window, WritingWindow)
        qtbot.waitUntil(lambda: not window.busy and window.media is not None)
        dialog = window.findChild(VirtualDiscDialog)
        assert dialog is not None and not dialog.isVisible()
        window.virtual_disc_button.click()
        assert dialog.isVisible() and dialog.insert.isVisible()
        dialog.insert.click()
        assert not dialog.isVisible()
        qtbot.waitUntil(lambda: not window.busy and window.media is not None)
        assert window.media is not None and window.media.blank
        assert window.virtual_disc_button.isEnabled()
    finally:
        close(qtbot, main)
