"""Clear Actual CD Information and the Edit Extended Track Information chooser."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog, QLineEdit
from pytestqt.qtbot import QtBot
from support.playback_ui import close, window_for

from openaudiocopy.library.model import Artwork, DiscIdentifier
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.state import Disc, Track, clear_disc_information
from openaudiocopy.ui.workflows.clear_information import ClearInformationDialog
from openaudiocopy.ui.workflows.extended_information import (
    ExtendedInformationDialog,
    TrackChooserDialog,
)


def described_disc() -> Disc:
    return Disc(
        title="Album",
        artist="Artist",
        performer="Performer",
        conductor="Conductor",
        ensemble="Ensemble",
        publisher="Label",
        year="2020",
        genre="Jazz",
        composer="Composer",
        comment="Comment",
        category="jazz",
        various_artists=True,
        upc="0123456789012",
        extended="Album notes",
        tags=(("CATALOGNUMBER", "CAT-1"),),
        first_track=3,
        disc_count=2,
        disc_number=1,
        identifiers=(DiscIdentifier("musicbrainz-release", "release"),),
        artwork=(Artwork(b"cover", "image/png", "front"),),
        tracks=[
            Track(
                number,
                f"Title {number}",
                artist="Track artist",
                composer="Track composer",
                copy_crc="1234ABCD",
                extended="Track notes",
                tags=(("ISRC", f"USABC240000{number}"), ("LYRICIST", "Writer")),
            )
            for number in (1, 2)
        ],
    )


def test_clearing_deletes_the_information_and_keeps_what_the_disc_holds() -> None:
    disc = described_disc()
    clear_disc_information(disc, "  Song ")

    assert disc == Disc(
        category="misc",
        upc="0123456789012",
        first_track=3,
        metadata_defaults={"category": "misc", "various_artists": False},
        tracks=[
            Track(
                number,
                f"Song {number:02d}",
                copy_crc="1234ABCD",
                tags=(("ISRC", f"USABC240000{number}"),),
            )
            for number in (1, 2)
        ],
    )
    with pytest.raises(ValueError, match="base name"):
        clear_disc_information(disc, "  ")


def test_clear_asks_with_a_remembered_base_name(qtbot: QtBot, tmp_path: Path) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        controller = window.controller
        titles = [track.title for track in controller.disc.tracks]
        controller.execute("clear_metadata")
        dialog = window.active_dialog
        assert isinstance(dialog, ClearInformationDialog)
        assert dialog.windowTitle() == "Clear"
        assert dialog.base_name.text() == "Track"

        # Cancel leaves everything as it was.
        dialog.reject()
        assert [track.title for track in controller.disc.tracks] == titles

        controller.execute("clear_metadata")
        dialog = window.active_dialog
        assert isinstance(dialog, ClearInformationDialog)
        dialog.base_name.clear()
        ok = dialog.buttons.buttons()[0]
        assert not ok.isEnabled()
        dialog.base_name.setText("Song")
        dialog.accept()

        assert controller.disc.title == ""
        assert controller.disc.tracks[0].title == "Song 01"
        title = window.metadata.fields["title"]
        assert isinstance(title, QLineEdit) and title.text() == ""
        assert window.model.tracks[1].title == "Song 02"
        assert (
            Preferences(controller.settings.path).get("metadata/clear_base_name")
            == "Song"
        )

        controller.execute("clear_metadata")
        dialog = window.active_dialog
        assert isinstance(dialog, ClearInformationDialog)
        assert dialog.base_name.text() == "Song"
        dialog.reject()
    finally:
        close(qtbot, window)


def test_track_chooser_edits_tracks_in_turn(qtbot: QtBot, tmp_path: Path) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        controller = window.controller
        window.table.selectRow(1)
        controller.execute("extended_information")
        chooser = window.active_dialog
        assert isinstance(chooser, TrackChooserDialog)
        assert chooser.list.currentRow() == 1
        assert chooser.extended.isDefault()
        assert chooser.list.item(0).text() == (
            f"Track 01 · {controller.disc.tracks[0].title}"
        )

        chooser.extended.click()
        editor = chooser.findChild(ExtendedInformationDialog)
        assert editor is not None and editor.isVisible()
        editor.editor.setPlainText("Recorded live.")
        editor.accept()
        assert controller.disc.tracks[1].extended == "Recorded live."
        assert chooser.list.item(1).font().bold()
        assert not chooser.list.item(0).font().bold()

        # The chooser stays open for the next track.
        assert chooser.isVisible()
        chooser.list.setCurrentRow(0)
        chooser.extended.click()
        editors = [
            dialog
            for dialog in chooser.findChildren(ExtendedInformationDialog)
            if dialog.isVisible()
        ]
        assert len(editors) == 1
        editors[0].reject()
        assert controller.disc.tracks[0].extended == ""

        chooser.ok.click()
        assert chooser.result() == QDialog.DialogCode.Accepted
        assert not chooser.isVisible()
    finally:
        close(qtbot, window)
