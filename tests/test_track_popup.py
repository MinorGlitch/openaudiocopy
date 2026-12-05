"""The track list's right-click menu follows EAC's popup."""

from pathlib import Path

from PySide6.QtWidgets import QMenu
from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow


def outline(menu: QMenu) -> list[object]:
    items: list[object] = []
    for action in menu.actions():
        child = action.menu()
        if isinstance(child, QMenu):
            items.append((child.title(), outline(child)))
        elif action.isSeparator():
            items.append("-")
        else:
            items.append(action.text())
    return items


def submenu(menu: QMenu, title: str) -> QMenu:
    for action in menu.actions():
        child = action.menu()
        if isinstance(child, QMenu) and child.title() == title:
            return child
    raise AssertionError(title)


def test_the_popup_has_eac_s_submenus_and_cd_player_functions(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")

    menu = window.track_menu()

    assert outline(menu) == [
        ("&Copy Selected Tracks", ["Uncompressed...", "Compressed..."]),
        ("C&opy && Test Selected Tracks", ["Uncompressed...", "Compressed..."]),
        "&Test Selected Tracks",
        "-",
        (
            "Edit",
            [
                "Select &All",
                "&Invert Selection",
                "-",
                "Rename Track",
                "-",
                "S&huffle",
                ("&Sort", ["By &Tracknumber", "By &Name", "By &Length"]),
            ],
        ),
        (
            "CD Player Functions",
            ["Play", "Pause", "Stop", "Next Title", "Previous Title"],
        ),
        (
            "Options",
            [
                "&Drive Options...",
                "&OAC Options...",
                "&Compression Options...",
                "&Database Options...",
                "&WAV Editor Options...",
            ],
        ),
    ]


def test_the_popup_s_sort_and_player_items_act_on_the_track_list(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    menu = window.track_menu()
    edit = submenu(menu, "Edit")
    sort = submenu(edit, "&Sort")
    player = submenu(menu, "CD Player Functions")
    numbers = [track.number for track in window.model.tracks]

    by_length = next(a for a in sort.actions() if a.text() == "By &Length")
    by_length.trigger()
    lengths = [track.display_length_frames for track in window.model.tracks]
    assert lengths == sorted(lengths)
    by_number = next(a for a in sort.actions() if a.text() == "By &Tracknumber")
    by_number.trigger()
    assert [track.number for track in window.model.tracks] == numbers

    # Play is the toolbar's own Play: both are enabled or neither is.
    play = next(a for a in player.actions() if a.text() == "Play")
    assert play.isEnabled() == window.drive.buttons["play"].isEnabled()


def test_window_size_and_columns_return_next_session(
    qtbot: QtBot, tmp_path: Path
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    window = MainWindow(settings=settings)
    qtbot.addWidget(window)
    window.show()
    window.resize(1300, 700)
    window.table.setColumnWidth(1, 333)
    window.table.horizontalHeader().moveSection(2, 0)
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible())

    again = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(again)

    assert again.table.columnWidth(1) == 333
    assert again.table.horizontalHeader().logicalIndex(0) == 2
    assert settings.get("window/main/geometry")
    # Qt keeps a restored window on the screen, which is narrow in tests.
    assert again.height() == 700
