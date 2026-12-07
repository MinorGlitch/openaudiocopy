"""The Import Profile review: presets in a table, each note once and grouped."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QTableWidgetItem, QTreeWidgetItem
from pytestqt.qtbot import QtBot

import openaudiocopy.ui.workflows.profile_import as profile_import
from openaudiocopy.core.models.encoding import (
    CommandSettings,
    FlacSettings,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.importing.model import ImportNote, NoteKind, ProfileImport
from openaudiocopy.importing.profiles import read_profile
from openaudiocopy.preferences import Preferences, ProfileStore
from openaudiocopy.ui.workflows.profile_import import ProfileImportDialog

FIXTURE = Path(__file__).parent / "fixtures/eac/fresh-EACV1300-1-2-1.cfg"
OMITTED = "This EAC preference has no supported native equivalent and is omitted."


def text(item: QTableWidgetItem | QTreeWidgetItem | None) -> str:
    assert item is not None
    if isinstance(item, QTreeWidgetItem):
        return item.text(0)
    return item.text()


def review(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    incoming: ProfileImport,
) -> ProfileImportDialog:
    monkeypatch.setattr(profile_import, "read_profile", lambda _path: incoming)
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.update({}, outputs=(OutputPreset(name="My FLAC"),))
    store = ProfileStore(tmp_path / "profiles", preferences)
    dialog = ProfileImportDialog(FIXTURE, store)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: dialog.incoming is not None)
    return dialog


def test_imported_presets_are_listed_with_what_they_replace(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outputs = (
        OutputPreset(
            identifier="imported-1",
            name="Imported encoder 1",
            settings=CommandSettings(
                scheme="flac", extension="flac", arguments="-8 %source% -o %dest%"
            ),
            executable="C:\\Program Files\\FLAC\\flac.exe",
            write_tags=False,
        ),
        OutputPreset(
            identifier="imported-2", name="Imported encoder 2", settings=Mp3Settings()
        ),
        OutputPreset(identifier="imported-3", name="Archive", settings=FlacSettings(8)),
    )
    incoming = replace(read_profile(FIXTURE), outputs=outputs)
    dialog = review(qtbot, tmp_path, monkeypatch, incoming)

    assert dialog.tabs.tabText(1) == "Output presets (3)"
    assert dialog.import_outputs.isChecked()
    assert "replace this profile's output presets (My FLAC)" in (
        dialog.outputs_replaced.text()
    )
    rows = [
        [text(dialog.presets.item(row, column)) for column in range(5)]
        for row in range(dialog.presets.rowCount())
    ]
    assert rows == [
        [
            "Imported encoder 1",
            "Command line",
            "FLAC Encoder, .flac: -8 %source% -o %dest%",
            "C:\\Program Files\\FLAC\\flac.exe",
            "Album folder",
        ],
        ["Imported encoder 2", "MP3", "VBR quality 2", "Bundled", "Album folder"],
        ["Archive", "FLAC", "Compression level 8", "Bundled", "Album folder"],
    ]


def test_notes_are_grouped_once_with_the_settings_they_cover(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    notes = (
        ImportNote("RecordPath", OMITTED),
        ImportNote("UndoPath", OMITTED),
        # The same note twice is listed once.
        ImportNote("UndoPath", OMITTED),
        ImportNote(
            "Output presets",
            "Review the encoder program's path on this computer.",
            NoteKind.REVIEW,
        ),
        ImportNote(
            "NormalizeToLevel",
            "Converted to the displayed whole percentage; raw amplitude is discarded.",
            NoteKind.CHANGED,
        ),
    )
    incoming = replace(read_profile(FIXTURE), notes=notes)
    dialog = review(qtbot, tmp_path, monkeypatch, incoming)

    assert dialog.tabs.tabText(3) == "Notes (1 to review)"
    tree = dialog.notes
    sections = [tree.topLevelItem(n) for n in range(tree.topLevelItemCount())]
    assert [item.text(0) for item in sections if item is not None] == [
        "Needs your review (1)",
        "Imported differently from EAC (1)",
        "Not imported (2)",
    ]
    omitted = sections[2]
    assert omitted is not None and omitted.childCount() == 1
    message = omitted.child(0)
    assert message is not None
    assert message.text(0) == f"{OMITTED} (2)"
    fields = [text(message.child(n)) for n in range(message.childCount())]
    assert fields == ["RecordPath", "UndoPath"]
    # Short lists stay open; the review section is always open.
    assert message.isExpanded() and sections[0] is not None
    assert sections[0].isExpanded()


def test_a_valid_name_clears_the_name_error(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = review(qtbot, tmp_path, monkeypatch, read_profile(FIXTURE))
    ready = dialog.status.text()

    # Typing "EAC import" letter by letter passes through "EAC ".
    dialog.name.setText("EAC ")
    assert (
        dialog.status.text() == "Use a profile name valid on macOS, Windows and Linux"
    )
    assert not dialog.save_button.isEnabled()
    dialog.name.setText("EAC import")

    assert dialog.status.text() == ready
    assert dialog.save_button.isEnabled()
