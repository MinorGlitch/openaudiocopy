"""The album fields and track list editing: suggestions, Return and tooltips."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLineEdit
from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.models.tracks import Column


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    widget = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(widget)
    widget.show()
    qtbot.waitExposed(widget)
    widget.controller.load_virtual("quick")
    return widget


def field(window: MainWindow, name: str) -> QLineEdit:
    widget = window.metadata.fields[name]
    assert isinstance(widget, QLineEdit)
    return widget


def test_album_fields_carry_eac_s_tooltips(window: MainWindow) -> None:
    fields = window.metadata.fields
    assert fields["title"].toolTip() == "Album Title"
    assert fields["artist"].toolTip() == "Album Artist"
    assert fields["year"].toolTip() == "Production Year Of Album"
    assert fields["genre"].toolTip() == "Album MP3 Genre"
    # Long titles are kept whole rather than cut at EAC's 127 characters.
    title = field(window, "title")
    title.setText("x" * 300)
    assert len(title.text()) == 300


def test_artist_fields_suggest_names_by_any_part(
    window: MainWindow, qtbot: QtBot
) -> None:
    artist = field(window, "artist")
    completer = artist.completer()
    assert completer is not None
    assert field(window, "title").completer() is None

    completer.setCompletionPrefix("example")
    matches = completer.completionModel()
    assert matches.index(0, 0).data() == "The Example Ensemble"
    performer = field(window, "performer").completer()
    assert performer is not None and performer.model() is not None


def test_return_moves_through_the_album_fields_in_eac_s_order(
    window: MainWindow, qtbot: QtBot
) -> None:
    title = field(window, "title")
    title.setFocus()
    qtbot.waitUntil(title.hasFocus)

    qtbot.keyClick(title, Qt.Key.Key_Return)
    assert QApplication.focusWidget() is field(window, "artist")
    qtbot.keyClick(
        field(window, "artist"), Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier
    )
    assert QApplication.focusWidget() is title

    # After the disc numbers the track list takes over at the first track.
    number = window.cover.disc_number
    number.setFocus()
    qtbot.keyClick(number, Qt.Key.Key_Return)
    assert window.table.hasFocus()
    assert window.table.currentIndex().row() == 0


def test_return_in_the_track_list_edits_the_next_track(
    window: MainWindow, qtbot: QtBot
) -> None:
    table = window.table
    # Nothing highlighted: F2 edits the first track's title.
    table.setCurrentIndex(table.model().index(-1, -1))
    table.rename_current()
    editor = QApplication.focusWidget()
    assert isinstance(editor, QLineEdit)
    editor.setText("Renamed")

    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: table.currentIndex().row() == 1)
    assert window.controller.disc.tracks[0].title == "Renamed"
    following = QApplication.focusWidget()
    assert isinstance(following, QLineEdit)
    assert table.currentIndex().column() == Column.TITLE

    qtbot.keyClick(following, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    qtbot.waitUntil(lambda: table.currentIndex().row() == 0)
