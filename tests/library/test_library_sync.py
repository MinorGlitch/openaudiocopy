"""The loaded CD's library entry follows its CD information."""

import threading
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog
from pytestqt.qtbot import QtBot
from support.playback_ui import close, window_for

from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.library.model import AlbumMetadata, DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.ui.library_sync import has_information
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.state import clear_disc_information
from openaudiocopy.ui.workflows.clear_information import ClearInformationDialog


def saved(window: MainWindow, path: Path | None = None) -> Library:
    controller = window.controller
    return Library(path or controller.persistence.library_location())


def toc(window: MainWindow) -> str:
    record = window.controller._library_record(window.controller.disc)
    assert record is not None and record.toc_hash is not None
    return record.toc_hash


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path):  # noqa: ANN201
    main, _ = window_for(qtbot, tmp_path)
    yield main
    close(qtbot, main)


def test_an_edit_updates_the_cds_own_entry(qtbot: QtBot, window: MainWindow) -> None:
    controller = window.controller
    library_id = controller.disc.library_id
    assert library_id is not None

    controller.disc.title = "Renamed album"
    controller.disc.tracks[0].title = "Renamed first track"
    controller.library_sync.check()

    library = saved(window)
    qtbot.waitUntil(lambda: library.get(library_id).metadata.title == "Renamed album")
    record = library.get(library_id)
    assert record.tracks[0].title == "Renamed first track"
    # The same entry, not a second one.
    assert len(library.find_by_toc(toc(window))) == 1


def test_a_cd_without_information_gets_no_entry_until_some_is_entered(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    controller = window.controller
    fresh = tmp_path / "fresh.sqlite3"
    controller.library_sync._library = lambda: fresh
    disc = controller.disc
    disc.library_id = None
    clear_disc_information(disc, "Track")
    window.cover.set_disc(disc)
    controller.library_sync.check()
    qtbot.wait(200)
    assert not fresh.exists() or not Library(fresh).find_by_toc(toc(window))

    disc.artist = "Somebody"
    controller.library_sync.check()
    qtbot.waitUntil(lambda: bool(Library(fresh).find_by_toc(toc(window))))
    qtbot.waitUntil(lambda: disc.library_id is not None)
    (record,) = Library(fresh).find_by_toc(toc(window))
    assert record.metadata.artist == "Somebody"
    assert record.identifier == disc.library_id


def test_clear_empties_the_entry_and_undo_brings_it_back(
    qtbot: QtBot, window: MainWindow
) -> None:
    controller = window.controller
    library_id = controller.disc.library_id
    assert library_id is not None
    library = saved(window)
    title = library.get(library_id).metadata.title
    first = controller.disc.tracks[0].title
    assert title and not window.menus.actions["undo_clear"].isEnabled()

    controller.execute("clear_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, ClearInformationDialog)
    dialog.done(QDialog.DialogCode.Accepted)
    assert window.menus.actions["undo_clear"].isEnabled()
    controller.library_sync.check()
    qtbot.waitUntil(lambda: not library.get(library_id).metadata.title)
    assert library.get(library_id).tracks[0].title != first

    controller.execute("undo_clear")
    assert controller.disc.tracks[0].title == first
    assert not window.menus.actions["undo_clear"].isEnabled()
    controller.library_sync.check()
    qtbot.waitUntil(lambda: library.get(library_id).metadata.title == title)
    assert library.get(library_id).tracks[0].title == first


def test_a_change_is_saved_before_the_disc_is_replaced(
    qtbot: QtBot, window: MainWindow
) -> None:
    controller = window.controller
    library_id = controller.disc.library_id
    assert library_id is not None
    library = saved(window)

    controller.disc.comment = "Typed just before ejecting"
    controller.clear_disc()
    qtbot.waitUntil(
        lambda: library.get(library_id).metadata.comment == "Typed just before ejecting"
    )


def test_applied_information_outlasts_an_older_save_still_being_written(
    qtbot: QtBot, window: MainWindow
) -> None:
    controller = window.controller
    sync = controller.library_sync
    library_id = controller.disc.library_id
    assert library_id is not None
    library = saved(window)
    record = library.get(library_id)

    # An edit's save waits on the library thread while a lookup's result is
    # saved and applied, as when the timer fires during Get CD Information.
    release = threading.Event()
    sync._worker.submit(release.wait)
    controller.disc.title = "Typed before the lookup finished"
    sync.check()

    applied = replace(
        record,
        metadata=replace(record.metadata, title="From the lookup"),
    )
    library.update(applied, record.content_hash)
    controller._apply_library_record(applied)
    release.set()

    qtbot.waitUntil(lambda: not sync._writing)
    assert library.get(library_id).metadata.title == "From the lookup"


def test_placeholders_are_not_information() -> None:
    track = TrackRecord(
        number=1,
        title="Track 01",
        artist="",
        composer="",
        extended="",
        start=SectorAddress(0),
        duration=SectorCount(750),
    )
    empty = DiscRecord(
        metadata=AlbumMetadata(), tracks=(track,), lead_out=SectorAddress(750)
    )
    assert not has_information(empty)
    assert has_information(replace(empty, metadata=AlbumMetadata(year="1999")))
    named = replace(track, title="Overture")
    assert has_information(replace(empty, tracks=(named,)))


def test_an_edit_in_browse_database_reaches_the_loaded_cd(
    qtbot: QtBot, window: MainWindow
) -> None:
    from openaudiocopy.ui.workflows.library import LibraryDialog

    controller = window.controller
    library_id = controller.disc.library_id
    assert library_id is not None
    library = saved(window)
    record = library.get(library_id)

    controller.execute("browse_database")
    dialog = window.active_dialog
    assert isinstance(dialog, LibraryDialog)
    edited = replace(record, metadata=replace(record.metadata, title="Edited there"))
    library.update(edited, record.content_hash)
    dialog.record_saved.emit(edited)
    assert controller.disc.title == "Edited there"

    # The screen now matches the entry, so nothing is saved over it.
    controller.library_sync.check()
    qtbot.wait(200)
    assert library.get(library_id).metadata.title == "Edited there"
    dialog.reject()
