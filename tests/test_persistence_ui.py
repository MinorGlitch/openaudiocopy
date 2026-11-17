from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLineEdit,
    QWidget,
)
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.importing.database import LibraryImport
from openaudiocopy.library.merge import MergeMode
from openaudiocopy.library.model import (
    AlbumMetadata,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)
from openaudiocopy.library.repository import Library
from openaudiocopy.preferences import Preferences, ProfileStore
from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows import database_import
from openaudiocopy.ui.workflows.library import LibraryEditDialog
from openaudiocopy.ui.workflows.profile_import import ProfileImportDialog


def test_profile_review_saves_selected_fields_without_applying(
    qtbot: QtBot, tmp_path: Path
) -> None:
    prefs = Preferences(tmp_path / "current.cfg")
    working_folder = str(tmp_path / "working-audio")
    prefs.update({"editor/general/temporary_path": working_folder})
    store = ProfileStore(tmp_path / "profiles", prefs)
    source = Path(__file__).parent / "fixtures/eac/fresh-typed.cfw"

    dialog = ProfileImportDialog(source, store)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.incoming is not None)

    assert "editor/general/undo_path" not in dialog.keys
    row = dialog.keys.index("editor/general/follow_playback")
    item = dialog.settings.item(row, 0)

    assert item is not None

    item.setCheckState(Qt.CheckState.Unchecked)
    dialog.name.setText("My imported profile")
    dialog.save_button.click()
    qtbot.waitUntil(lambda: dialog.result() == QDialog.DialogCode.Accepted)
    native = load_profile(tmp_path / "profiles/My imported profile.cfg")

    assert native.settings.get("editor/general/follow_playback") is True
    assert native.settings.values["editor/general/temporary_path"] == ""
    assert prefs.drives == ()
    assert prefs.get("editor/general/temporary_path") == working_folder


def test_database_preview_commits_and_recognizes_repeat_import(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library = Library(tmp_path / "library.sqlite")
    record = DiscRecord(AlbumMetadata(title="Album"), (TrackRecord(1, "Track"),))
    monkeypatch.setattr(
        database_import,
        "prepare_database",
        lambda _path, _token: LibraryImport((record,), ()),
    )
    dialog = database_import.DatabaseImportDialog(tmp_path / "source.sdf", library.path)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.model is not None)

    assert dialog.import_button.isEnabled() and library.count() == 0

    dialog.import_button.click()
    qtbot.waitUntil(lambda: dialog.import_result is not None)

    assert dialog.import_result is not None
    assert library.count() == 1 and dialog.import_result.added == 1

    # Same source is a no-op on the second import, even without geometry.
    again = database_import.DatabaseImportDialog(tmp_path / "source.sdf", library.path)
    qtbot.addWidget(again)
    again.show()
    qtbot.waitUntil(lambda: again.model is not None)
    again.import_button.click()
    qtbot.waitUntil(lambda: again.import_result is not None)

    assert again.import_result is not None
    assert again.import_result.unchanged == 1 and library.count() == 1


def test_database_identity_choice_works_through_table_editor(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    library = Library(tmp_path / "library.sqlite")
    record = DiscRecord(
        AlbumMetadata(title="Original"),
        (TrackRecord(1, "Track"),),
        identifiers=(DiscIdentifier("cddb", "00000001"),),
    )
    library.commit(library.preview([record]))

    incoming = replace(record, metadata=AlbumMetadata(title="Another edition"))
    monkeypatch.setattr(
        database_import,
        "prepare_database",
        lambda _path, _token: LibraryImport((incoming,), ()),
    )

    dialog = database_import.DatabaseImportDialog(tmp_path / "source.sdf", library.path)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.model is not None)

    assert dialog.model is not None
    assert not dialog.import_button.isEnabled()

    dialog.table.edit(dialog.model.index(0, 4))
    editor = dialog.table.findChild(QComboBox)

    assert editor is not None

    editor.setCurrentIndex(editor.findData(MergeMode.SEPARATE))
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    qtbot.waitUntil(dialog.import_button.isEnabled)

    assert dialog.model.choices[0] == MergeMode.SEPARATE

    dialog.import_button.click()
    qtbot.waitUntil(lambda: dialog.import_result is not None)

    assert library.count() == 2


def test_editor_preserves_unedited_nulls_geometry_and_artwork(
    qtbot: QtBot, tmp_path: Path
) -> None:
    library = Library(tmp_path / "library.sqlite")
    record = DiscRecord(
        AlbumMetadata(title="Original", comment=None), (TrackRecord(1, "Track"),)
    )
    library.commit(library.preview([record]))
    stored = library.get(library.list_discs()[0][0])

    parent = QWidget()
    qtbot.addWidget(parent)

    dialog = LibraryEditDialog(library, stored, parent)
    qtbot.addWidget(dialog)
    dialog.show()

    dialog.controls["title"].setText("Edited")
    dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
    qtbot.waitUntil(lambda: dialog.result() == QDialog.DialogCode.Accepted)

    result = library.get(stored.identifier)

    assert result == replace(stored, metadata=replace(stored.metadata, title="Edited"))
    assert result.metadata.comment is None


def test_editing_long_track_text_does_not_truncate_imported_content(
    qtbot: QtBot, tmp_path: Path
) -> None:
    library = Library(tmp_path / "library.sqlite")
    text = "Long metadata " * 3000
    record = DiscRecord(tracks=(TrackRecord(1, extended=text),))
    library.commit(library.preview([record]))
    stored = library.get(library.list_discs()[0][0])

    parent = QWidget()
    qtbot.addWidget(parent)
    dialog = LibraryEditDialog(library, stored, parent)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.tabs.setCurrentIndex(1)
    dialog.tracks.edit(dialog.tracks.model().index(0, 4))
    editor = dialog.tracks.findChild(QLineEdit)

    assert editor is not None and editor.text() == text

    editor.setText(text + "edited")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    item = dialog.tracks.item(0, 4)

    assert item is not None

    qtbot.waitUntil(lambda: item.text() == text + "edited")
    dialog.buttons.button(QDialogButtonBox.StandardButton.Save).click()
    qtbot.waitUntil(lambda: dialog.result() == QDialog.DialogCode.Accepted)

    assert library.get(stored.identifier).tracks[0].extended == text + "edited"


def test_window_closes_after_worker_cancellation(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = []

    def slow_prepare(_path: Path, token: CancellationToken) -> LibraryImport:
        entered.append(True)

        while True:
            token.wait(0.01)

    monkeypatch.setattr(database_import, "prepare_database", slow_prepare)
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda *args: (str(tmp_path / "source.sdf"), ""),
    )

    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"),
        library_path=tmp_path / "library.sqlite",
    )
    qtbot.addWidget(window)
    window.show()

    window.menus.actions["import_database"].trigger()
    qtbot.waitUntil(lambda: bool(entered))

    ticks = []
    QTimer.singleShot(0, lambda: ticks.append(True))
    qtbot.waitUntil(lambda: bool(ticks))

    window.close()
    qtbot.waitUntil(lambda: not window.isVisible())

    assert Library(tmp_path / "library.sqlite").count() == 0
