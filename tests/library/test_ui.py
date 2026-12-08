"""Real virtual-library lookup, review, pagination and cancellation workflows."""

from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QMessageBox
from pytestqt.qtbot import QtBot
from shiboken6 import isValid
from support.virtual_disc import load_virtual

from openaudiocopy.application.library_files import backup_library, restore_library
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.importing.database import LibraryImport
from openaudiocopy.library.lookups import LookupState, LookupStore, SavedLookup
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.query import LibraryFilter, LibraryQuery, search_library
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.models import LookupResult
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.workflows import database_import
from openaudiocopy.ui.workflows.library import LibraryDialog
from openaudiocopy.ui.workflows.metadata_batch import MetadataBatchDialog


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.show()
    window.controller.load_virtual("quick", Scenario.LIBRARY)
    window.controller.settings.update({"metadata/provider/offline": True})
    return window


def test_library_search_batch_review_and_restart_use_closed_demo(
    window: MainWindow, qtbot: QtBot
) -> None:
    controller = window.controller
    controller.execute("browse_database")
    browser = window.active_dialog
    assert isinstance(browser, LibraryDialog)
    qtbot.waitUntil(lambda: browser.library is not None and not browser.busy)
    assert browser._count >= 5
    browser.filter.setCurrentIndex(
        browser.filter.findData(LibraryFilter.MISSING_METADATA)
    )
    qtbot.waitUntil(lambda: not browser.busy and browser.table.topLevelItemCount() > 0)
    before = browser.selection()[0]
    browser.lookup.click()
    batch = window.active_dialog
    assert isinstance(batch, MetadataBatchDialog)
    qtbot.waitUntil(lambda: batch.store is not None and not batch.busy)
    batch.provider.setCurrentIndex(batch.provider.findData("musicbrainz"))
    batch.add.click()
    qtbot.waitUntil(lambda: not batch.busy and len(batch.jobs) == 1)
    batch.reject()
    qtbot.waitUntil(lambda: window.active_dialog is browser and not browser.busy)
    browser.queue.click()
    batch = window.active_dialog
    assert isinstance(batch, MetadataBatchDialog)
    qtbot.waitUntil(lambda: not batch.busy and len(batch.jobs) == 1)
    batch.run.click()
    qtbot.waitUntil(
        lambda: not batch.busy and batch.jobs[0].state == LookupState.READY,
        timeout=10000,
    )
    assert batch.store is not None
    current = batch.store.library.get(before.identifier)
    assert current.content_hash == before.content_hash
    batch.review.click()
    qtbot.waitUntil(lambda: batch._review is not None)
    review = batch._review
    assert review is not None
    if review.selected_candidate is None:
        review.releases.selectRow(0)
    qtbot.waitUntil(lambda: not review.busy and review.selected_candidate is not None)
    review.use_all.click()
    review.buttons.button(QDialogButtonBox.StandardButton.Apply).click()
    qtbot.waitUntil(lambda: batch._review is None and not batch.busy)
    assert batch.jobs[0].state == LookupState.APPLIED
    assert (
        batch.store.library.get(before.identifier).content_hash != before.content_hash
    )
    batch.reject()
    qtbot.waitUntil(lambda: window.active_dialog is browser)
    browser.reject()


def test_browser_expands_tracks_copies_disc_and_opens_selected_track(
    window: MainWindow, qtbot: QtBot
) -> None:
    window.controller.execute("browse_database")
    browser = window.active_dialog
    assert isinstance(browser, LibraryDialog)
    qtbot.waitUntil(lambda: browser.library is not None and not browser.busy)
    assert browser.tools.isHidden()
    root = browser.table.topLevelItem(0)
    assert root is not None
    root.setExpanded(True)
    qtbot.waitUntil(lambda: not browser.busy)
    assert browser.library is not None
    record = browser.library.get(browser.selection()[0].identifier)
    assert root.childCount() == len(record.tracks)
    child = root.child(0)
    assert child is not None
    assert child.text(0) == f"01. {record.tracks[0].title or ''}"
    browser.table.setCurrentItem(child)
    browser.clipboard.click()
    qtbot.waitUntil(lambda: not browser.busy)
    copied = QApplication.clipboard().text()
    assert (record.metadata.title or "") in copied
    assert (record.tracks[0].title or "") in copied
    assert "01.\t" in copied
    browser.edit.click()
    qtbot.waitUntil(lambda: browser._editor is not None)
    editor = browser._editor
    assert editor is not None
    assert editor.tabs.currentWidget() is editor.tracks
    assert editor.tracks.currentRow() == 0
    editor.reject()
    qtbot.waitUntil(lambda: browser._editor is None and not browser.busy)
    browser.reject()


@pytest.mark.parametrize("action", ("close", "replace"))
def test_queued_library_apply_stays_with_open_insertion(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    controller = window.controller
    controller.execute("browse_database")
    browser = window.active_dialog
    assert isinstance(browser, LibraryDialog)
    qtbot.waitUntil(lambda: not browser.busy)
    drive = controller.audio_drive
    assert drive is not None
    browser.selected_record = record_from_disc(
        controller.disc, drive.layout, window.cover.data
    )
    applied = []
    monkeypatch.setattr(controller.persistence, "apply_record", applied.append)
    if action == "close":
        browser.finished.connect(lambda _result: window.close())
    else:
        browser.finished.connect(
            lambda _result: controller.load_virtual("quick", Scenario.LIBRARY)
        )
    browser.accept()
    qtbot.wait(20)
    assert applied == []


def test_queued_library_apply_is_disconnected_when_main_is_destroyed(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This window deletes itself; registering it for qtbot cleanup would close an
    # already deleted C++ object during test teardown.
    main = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    main.show()
    load_virtual(main.controller, "quick", Scenario.LIBRARY)
    main.controller.execute("browse_database")
    browser = main.active_dialog
    assert isinstance(browser, LibraryDialog)
    qtbot.waitUntil(lambda: not browser.busy)
    drive = main.controller.audio_drive
    assert drive is not None
    browser.selected_record = record_from_disc(
        main.controller.disc, drive.layout, main.cover.data
    )
    applied = []
    monkeypatch.setattr(main.controller.persistence, "apply_record", applied.append)
    main.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    browser.finished.connect(lambda _result: main.close())
    browser.accept()

    # The window closes once its workspace work allows, then deletes itself.
    def deleted() -> bool:
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        return not isValid(main)

    qtbot.waitUntil(deleted)
    qtbot.wait(20)
    assert applied == []


def test_stale_batch_apply_shows_error_and_preserves_user_edit(
    window: MainWindow, qtbot: QtBot
) -> None:
    controller = window.controller
    controller.execute("browse_database")
    browser = window.active_dialog
    assert isinstance(browser, LibraryDialog)
    qtbot.waitUntil(lambda: not browser.busy)
    browser.lookup.click()
    batch = window.active_dialog
    assert isinstance(batch, MetadataBatchDialog)
    qtbot.waitUntil(lambda: not batch.busy)
    batch.add.click()
    qtbot.waitUntil(lambda: not batch.busy and bool(batch.jobs))
    batch.run.click()
    qtbot.waitUntil(lambda: not batch.busy and batch.jobs[0].state == LookupState.READY)
    batch.review.click()
    qtbot.waitUntil(lambda: batch._review is not None)
    review = batch._review
    assert review is not None and batch.store is not None
    if review.selected_candidate is None:
        review.releases.selectRow(0)
    current = review.current
    batch.store.library.update(
        replace(current, metadata=replace(current.metadata, title="My later edit")),
        current.content_hash,
    )
    review.use_all.click()
    review.apply()
    qtbot.waitUntil(lambda: not review.busy)
    assert "changed" in review.status.text()
    assert batch.store.library.get(current.identifier).metadata.title == "My later edit"
    review.reject()
    qtbot.waitUntil(lambda: batch._review is None and not batch.busy)
    batch.reject()
    qtbot.waitUntil(lambda: window.active_dialog is browser)
    browser.reject()


def test_library_delete_is_explicit_and_does_not_touch_loaded_disc(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = window.controller
    title = controller.disc.title
    controller.execute("browse_database")
    dialog = window.active_dialog
    assert isinstance(dialog, LibraryDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    count = dialog._count
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.No
    )
    dialog.delete.click()
    assert dialog._count == count
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes
    )
    dialog.delete.click()
    qtbot.waitUntil(lambda: not dialog.busy and dialog._count == count - 1)
    assert controller.disc.title == title
    dialog.reject()


def test_batch_close_cancels_worker_and_keeps_pending_job(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = window.controller
    controller.execute("browse_database")
    browser = window.active_dialog
    assert isinstance(browser, LibraryDialog)
    qtbot.waitUntil(lambda: not browser.busy)
    browser.lookup.click()
    batch = window.active_dialog
    assert isinstance(batch, MetadataBatchDialog)
    qtbot.waitUntil(lambda: not batch.busy)
    batch.add.click()
    qtbot.waitUntil(lambda: not batch.busy and bool(batch.jobs))
    entered = Event()

    def wait(
        _layout: DiscLayout,
        _current: DiscRecord,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> None:
        entered.set()
        cancel.wait(30)

    monkeypatch.setattr(batch.services["musicbrainz"], "lookup", wait)
    batch.run.click()
    qtbot.waitUntil(entered.is_set)
    path = batch.path
    batch.reject()
    qtbot.waitUntil(lambda: window.active_dialog is browser and not browser.busy)
    assert LookupStore(Library(path)).list()[0][0].state == LookupState.PENDING
    browser.reject()


def test_second_double_click_cannot_redirect_opening_review(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(window.controller.persistence.library_location())
    rows = tuple(
        row
        for row in search_library(library, LibraryQuery(), CancellationToken()).rows
        if row.toc_hash
    )[:2]
    window.controller.persistence.batch_metadata(rows)
    batch = window.active_dialog
    assert isinstance(batch, MetadataBatchDialog)
    qtbot.waitUntil(lambda: not batch.busy)
    batch.add.click()
    qtbot.waitUntil(lambda: not batch.busy and len(batch.jobs) == 2)
    batch.run.click()
    qtbot.waitUntil(
        lambda: (
            not batch.busy and all(job.state == LookupState.READY for job in batch.jobs)
        )
    )
    assert batch.store is not None
    first = batch.jobs[0]
    original = batch.store.review
    entered, release = Event(), Event()

    def delayed(job: SavedLookup) -> tuple[DiscRecord, LookupResult]:
        entered.set()
        assert release.wait(5)
        return original(job)

    monkeypatch.setattr(batch.store, "review", delayed)
    batch.table.selectRow(0)
    batch.review.click()
    qtbot.waitUntil(entered.is_set)
    try:
        batch.table.selectRow(1)
        batch.table.itemDoubleClicked.emit(batch.table.item(1, 1))
        assert batch._review_job == first
    finally:
        release.set()
    qtbot.waitUntil(lambda: batch._review is not None)
    review = batch._review
    assert review is not None and review.current.identifier == first.disc_id
    if review.selected_candidate is None:
        review.releases.selectRow(0)
    qtbot.waitUntil(lambda: not review.busy)
    review.use_all.click()
    review.apply()
    qtbot.waitUntil(lambda: batch._review is None and not batch.busy)
    assert (
        next(job for job in batch.jobs if job.identifier == first.identifier).state
        == LookupState.APPLIED
    )
    batch.reject()


def test_backup_delete_restore_and_current_export_controls(
    window: MainWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    window.controller.execute("browse_database")
    browser = window.active_dialog
    assert isinstance(browser, LibraryDialog)
    qtbot.waitUntil(lambda: not browser.busy)
    count = browser._count
    destination = tmp_path / "backup.sqlite3"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_args: (str(destination), "Library")
    )
    browser.backup.click()
    qtbot.waitUntil(lambda: not browser.busy and destination.exists())
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes
    )
    browser.delete.click()
    qtbot.waitUntil(lambda: not browser.busy and browser._count == count - 1)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *_args: (str(destination), "Library")
    )
    browser.restore.click()
    qtbot.waitUntil(lambda: not browser.busy and browser._count == count)
    browser.reject()
    destination = tmp_path / "information.csv"
    window.controller.execute("export_csv")
    export = window.active_dialog
    assert export is not None
    qtbot.waitUntil(destination.exists)
    assert "Album tags" in destination.read_text()
    export.reject()


def test_export_does_not_start_if_shutdown_occurs_in_file_chooser(
    window: MainWindow, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    destination = tmp_path / "information.csv"

    def choose(*_args: object) -> tuple[str, str]:
        window.close()
        return str(destination), "CSV"

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    window.controller.execute("export_csv")
    qtbot.waitUntil(lambda: not window.isVisible())
    assert not destination.exists()


def test_open_import_review_reports_restore_conflict_without_saving(
    window: MainWindow,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    library = Library(window.controller.persistence.library_location())
    current = None
    for identifier, _, _ in library.list_discs():
        record = library.get(identifier)
        toc_hash = record.toc_hash
        if toc_hash is not None and len(library.find_by_toc(toc_hash)) == 1:
            current = record
            break

    assert current is not None
    incoming = replace(
        current,
        metadata=replace(current.metadata, title="Imported title", genre="Jazz"),
    )
    monkeypatch.setattr(
        database_import,
        "prepare_database",
        lambda _path, _token: LibraryImport((incoming,), ()),
    )
    dialog = database_import.DatabaseImportDialog(tmp_path / "source.sdf", library.path)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.import_button.isEnabled)

    backup = tmp_path / "backup.sqlite3"
    cancel = CancellationToken()
    backup_library(library, backup, cancel)
    restored = replace(
        current,
        metadata=replace(
            current.metadata, title="Restored title", comment="Restored comment"
        ),
    )
    Library(backup).update(restored, current.content_hash)
    restore_library(library, backup, cancel)

    dialog.import_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.import_result is None
    assert dialog.isVisible()
    assert not dialog.import_button.isEnabled()
    assert "review the import again" in dialog.status.text()
    assert library.get(current.identifier) == restored
    dialog.reject()
