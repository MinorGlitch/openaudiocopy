"""EAC behaviour of the CD Layout Editor: prompts, selection, graph, playback."""

import struct
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QMessageBox,
    QTableWidgetItem,
    QWidget,
)
from pytestqt.qtbot import QtBot
from support.writing import wave_file, writer

from openaudiocopy.application.writing.project import OpenProject, open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.cd_text import TOO_MUCH_CD_TEXT
from openaudiocopy.ui.writing.window import (
    LEAVE_UNSAVED,
    LOAD_LAYOUT,
    NEW_LAYOUT,
    NOT_ACCEPTED,
    ONE_STREAM,
    WritingWindow,
)


def tracks(tmp_path: Path, count: int = 4, seconds: int = 10) -> OpenProject:
    paths = []
    for number in range(count):
        path = tmp_path / f"track{number}.wav"
        wave_file(path, seconds * 44100, value=1000 + number)
        paths.append(path)
    opened = open_files(tuple(paths), CancellationToken())
    titled = tuple(
        replace(track, title=f"T{number}")
        for number, track in enumerate(opened.project.tracks)
    )
    return replace(opened, project=replace(opened.project, tracks=titled))


def cell_text(item: QTableWidgetItem | None) -> str:
    assert item is not None
    return item.text()


def titles(window: WritingWindow) -> list[str]:
    assert window.opened is not None
    return [track.title for track in window.opened.project.tracks]


def answer(monkeypatch: pytest.MonkeyPatch, button: QMessageBox.StandardButton) -> None:
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: button)


def test_new_and_load_ask_before_replacing_a_layout(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    questions: list[str],
) -> None:
    window, _ = writer(qtbot, tmp_path)

    # An empty layout has nothing to lose.
    window.new.click()
    assert not questions

    window.set_project(tracks(tmp_path, 1))
    answer(monkeypatch, QMessageBox.StandardButton.No)
    window.new.click()
    assert window.opened is not None

    opened: list[str] = []
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda *_args: (opened.append("asked"), ("", ""))[1],
    )
    window.open_button.click()
    assert not opened and window.opened is not None

    asked: list[str] = []

    def yes(_parent: QWidget, _title: str, text: str, *_args: object) -> object:
        asked.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", yes)
    window.open_button.click()
    assert asked == [LOAD_LAYOUT] and opened == ["asked"]
    window.menu_actions["new"].trigger()
    assert asked == [LOAD_LAYOUT, NEW_LAYOUT]
    assert window.opened is None


def test_closing_asks_only_when_edits_are_unsaved(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    questions: list[str],
) -> None:
    window, _ = writer(qtbot, tmp_path)
    window.set_project(tracks(tmp_path, 2))
    assert not window.modified
    window.close_button.click()
    assert not questions and not window.isVisible()

    window, _ = writer(qtbot, tmp_path / "second")
    window.set_project(tracks(tmp_path, 2))
    window._select_points({(1, 1)})
    window.remove.click()
    assert window.modified and titles(window) == ["T0"]

    answer(monkeypatch, QMessageBox.StandardButton.No)
    window.close_button.click()
    assert window.isVisible()

    asked: list[str] = []

    def record(_parent: QWidget, _title: str, text: str, *_args: object) -> object:
        asked.append(text)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", record)
    window.close()
    assert asked == [LEAVE_UNSAVED] and window.isVisible()

    # Saving the CUE sheet leaves nothing unsaved.
    cue = tmp_path / "layout.cue"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(cue), ""))
    window.save_cue.click()
    qtbot.waitUntil(lambda: not window.busy)
    assert cue.exists() and not window.modified
    window.close_button.click()
    assert asked == [LEAVE_UNSAVED] and not window.isVisible()


def test_duplicate_files_are_confirmed_and_unreadable_files_listed(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window, _ = writer(qtbot, tmp_path)
    opened = tracks(tmp_path, 1)
    window.set_project(opened)
    existing = opened.sources[0].audio.path
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"not audio")
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        lambda *_args: ([str(existing), str(broken)], ""),
    )
    asked: list[str] = []

    def no(_parent: QWidget, _title: str, text: str, *_args: object) -> object:
        asked.append(text)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", no)
    # Record the error box when it opens: macOS shows a window-modal box as a
    # sheet, which is not found as a visible child window, and ignores message
    # box titles, so the box is known by its text.
    opened_boxes: list[QMessageBox] = []
    monkeypatch.setattr(QMessageBox, "open", lambda box: opened_boxes.append(box))
    window.add.click()
    qtbot.waitUntil(lambda: not window.busy)
    assert len(asked) == 1
    assert "already exists in your current layout" in asked[0]
    assert titles(window) == ["T0"] and not window.modified

    qtbot.waitUntil(lambda: bool(opened_boxes))
    (error,) = [box for box in opened_boxes if box.text().startswith(NOT_ACCEPTED)]
    assert str(broken) in error.text()
    error.accept()

    answer(monkeypatch, QMessageBox.StandardButton.Yes)
    window.add.click()
    qtbot.waitUntil(lambda: not window.busy)
    assert len(titles(window)) == 2 and window.modified


def test_selected_tracks_move_and_delete_together(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = writer(qtbot, tmp_path)
    window.set_project(tracks(tmp_path, 4))

    window._select_points({(1, 1), (3, 1)})
    assert window.remove.isEnabled() and not window.properties.isEnabled()
    window.up.click()
    assert titles(window) == ["T1", "T0", "T3", "T2"]
    assert window._selected_tracks() == {0, 2}

    window.menu_actions["down"].trigger()
    assert titles(window) == ["T0", "T1", "T2", "T3"]
    assert window._selected_tracks() == {1, 3}

    # Index Edit takes every selected row, as in EAC; Track Properties one track.
    assert window.menu_actions["edit"].isEnabled()
    assert not window.menu_actions["track_properties"].isEnabled()

    window.remove.click()
    assert titles(window) == ["T0", "T2"]

    window.table.clearSelection()
    assert not window.remove.isEnabled() and not window.up.isEnabled()


def test_dragging_moves_one_track_in_the_graph_and_tracks_in_the_list(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = writer(qtbot, tmp_path)
    window.set_project(tracks(tmp_path, 4))
    view = window.overview
    assert view.plan is not None
    y = 20

    def x(row: int) -> int:
        assert view.plan is not None
        track = view.plan.tracks[row]
        return round(view._x((max(0, track.start) + track.end) // 2))

    # Drag track 1 past the middle of track 3.
    qtbot.mousePress(view, Qt.MouseButton.LeftButton, pos=QPoint(x(0), y))
    qtbot.mouseMove(view, QPoint(x(1), y))
    qtbot.mouseMove(view, QPoint(x(2) + 20, y))
    qtbot.mouseRelease(view, Qt.MouseButton.LeftButton, pos=QPoint(x(2) + 20, y))
    assert titles(window) == ["T1", "T2", "T0", "T3"]
    assert window.modified and window._selected_tracks() == {2}

    # With two tracks selected, EAC refuses to move a stream.
    shown: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "information", lambda _parent, _title, text: shown.append(text)
    )
    qtbot.mouseClick(view, Qt.MouseButton.LeftButton, pos=QPoint(x(0), y))
    qtbot.mouseClick(
        view,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ControlModifier,
        QPoint(x(3), y),
    )
    assert window._selected_tracks() == {0, 3}
    assert view.selection == {(0, 1), (3, 1)}
    qtbot.mousePress(view, Qt.MouseButton.LeftButton, pos=QPoint(x(3), y))
    qtbot.mouseMove(view, QPoint(x(1), y))
    qtbot.mouseRelease(view, Qt.MouseButton.LeftButton, pos=QPoint(x(1), y))
    assert shown == [ONE_STREAM]
    assert titles(window) == ["T1", "T2", "T0", "T3"]

    # Selected list rows dropped before the first row move to the start.
    window._select_points({(2, 1), (3, 1)})
    window.table.rows_dropped.emit(0)
    assert titles(window) == ["T0", "T3", "T1", "T2"]
    window.table.rows_dropped.emit(window.table.rowCount())
    assert titles(window) == ["T1", "T2", "T0", "T3"]


def test_columns_show_relative_positions_and_file_numbers(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = writer(qtbot, tmp_path)
    opened = tracks(tmp_path, 2)
    second = replace(opened.project.tracks[1], pregap=150, indices=(300 * 588,))
    opened = replace(
        opened,
        project=replace(opened.project, tracks=(opened.project.tracks[0], second)),
    )
    window.set_project(opened)

    headers = [
        cell_text(window.table.horizontalHeaderItem(column))
        for column in range(window.table.columnCount())
    ]
    assert headers == [
        "Track",
        "Title",
        "Index",
        "Start",
        "Relative Position",
        "Length",
        "Source",
        "Flags",
    ]
    relative = {
        window._rows[row]: cell_text(window.table.item(row, 4))
        for row in range(window.table.rowCount())
    }
    assert relative == {
        (0, 1): "00:00.00",
        (1, 0): "−00:02.00",
        (1, 1): "00:00.00",
        (1, 2): "00:04.00",
    }
    assert cell_text(window.sources.horizontalHeaderItem(0)) == "Filenr"
    assert [cell_text(window.sources.item(row, 0)) for row in range(2)] == ["1", "2"]


def test_zooming_the_graph_adds_a_scroll_bar(qtbot: QtBot, tmp_path: Path) -> None:
    window, _ = writer(qtbot, tmp_path)
    window.set_project(tracks(tmp_path, 4))
    view = window.overview
    assert not window.overview_scroll.isVisible()

    window.zoom_in.click()
    window.zoom_in.click()
    assert view.zoom == 4 and window.overview_scroll.isVisible()
    assert window.overview_scroll.pageStep() == view.visible_sectors

    window.overview_scroll.setValue(window.overview_scroll.maximum())
    assert view.view_start == view.total_sectors - view.visible_sectors

    window.zoom_out.click()
    window.zoom_out.click()
    assert view.zoom == 1 and not window.overview_scroll.isVisible()
    assert not window.zoom_out.isEnabled()


def test_too_much_cd_text_is_refused_before_writing(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, backend = writer(qtbot, tmp_path)
    opened = tracks(tmp_path, 1)
    window.set_project(
        replace(opened, project=replace(opened.project, title="A" * 3100))
    )
    window.write_layout.click()
    window.write.click()
    assert window.write_options.error.text() == TOO_MUCH_CD_TEXT
    assert not window.busy and backend.media.blank

    window.cdtext.setChecked(False)
    window.write.click()
    assert window.busy
    qtbot.waitUntil(lambda: not window.busy, timeout=15000)


def test_layout_plays_in_the_virtual_workspace(qtbot: QtBot, tmp_path: Path) -> None:
    from support.playback_ui import close, window_for

    from openaudiocopy.ui.settings import SettingsDialog

    main, outputs = window_for(qtbot, tmp_path)
    try:
        main.controller.execute("write_disc")
        window = main.document_windows[-1]
        assert isinstance(window, WritingWindow)
        # Finding the recorder is followed by checking its disc, and the window
        # is briefly idle in between. Edits made while it is busy are ignored.
        qtbot.waitUntil(lambda: not window.busy and window.media is not None)
        assert not window.play_button.isEnabled()

        window.set_project(tracks(tmp_path, 3, seconds=6))
        assert window.play_button.isEnabled()
        assert not window.stop_button.isEnabled()

        # Playback starts at the selected track, as written to the disc.
        window._select_points({(2, 1)})
        window.play_button.click()
        qtbot.waitUntil(lambda: bool(outputs) and len(outputs[-1].pcm) >= 4000)
        assert struct.unpack_from("<hh", outputs[-1].pcm) == (1002, -1002)
        qtbot.waitUntil(lambda: window.overview.play_sector is not None)
        assert window.stop_button.isEnabled()
        assert window.position.text().startswith("Track: 03")

        window.pause_button.click()
        qtbot.waitUntil(lambda: main.controller.playback.service.state == "Paused")

        # Editing the layout stops playback of the old one.
        window.remove.click()
        qtbot.waitUntil(lambda: main.controller.playback.service.state == "Stopped")
        qtbot.waitUntil(lambda: window.overview.play_sector is None)

        # Options... opens the Write page, which holds the editor's options.
        window.options.click()
        dialog = main.active_dialog
        assert isinstance(dialog, SettingsDialog)
        assert dialog.tabs.tabText(dialog.tabs.currentIndex()) == "Write"
        uppercase = dialog.pages["Write"].controls["uppercase"]
        assert isinstance(uppercase, QCheckBox)
        uppercase.setChecked(True)
        dialog.accept()
        assert window.uppercase
    finally:
        close(qtbot, main)
