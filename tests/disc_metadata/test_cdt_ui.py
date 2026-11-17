"""CD-Text file review and export operate through the ordinary virtual workspace."""

from importlib.resources import files
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot

from openaudiocopy.application.cdtext_files import read_cdt
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.cdtext_files import (
    CdtExportDialog,
    show_cdt_export,
    show_cdt_import,
)
from openaudiocopy.ui.workflows.metadata import MetadataDialog


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MainWindow:
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("CD-Text files must not access the network")

    monkeypatch.setattr(HttpxTransport, "send", forbidden)
    widget = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(widget)
    widget.controller.load_virtual("quick")
    return widget


def import_dialog(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> MetadataDialog:
    source = tmp_path / "languages.cdt"
    source.write_bytes(
        files("openaudiocopy.demo")
        .joinpath("data/quick.cdtext-languages.bin")
        .read_bytes()[4:]
    )
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a: (str(source), ""))
    show_cdt_import(window.controller)
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    return dialog


def choose_french(dialog: MetadataDialog) -> None:
    french = next(
        index
        for index, item in enumerate(dialog.candidates)
        if item.description == "French"
    )
    row = next(
        row
        for row in range(dialog.releases.rowCount())
        if (item := dialog.releases.item(row, 0)) is not None
        and item.data(Qt.ItemDataRole.UserRole) == french
    )
    dialog.releases.selectRow(row)
    dialog.review.select_all()


def test_import_requires_language_review_then_updates_native_disc(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_title = window.controller.disc.title
    dialog = import_dialog(window, qtbot, tmp_path, monkeypatch)
    assert len(dialog.candidates) == 2 and dialog.selected_candidate is None
    assert window.controller.disc.title == old_title
    choose_french(dialog)
    dialog.apply()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert window.controller.disc.title == "Horizons ouverts"
    assert window.controller.disc.tracks[0].title == "Lumière du matin"


def test_import_cannot_overwrite_edits_made_during_review(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialog = import_dialog(window, qtbot, tmp_path, monkeypatch)
    choose_french(dialog)
    window.controller.disc.title = "My changed title"
    dialog.apply()
    assert window.controller.disc.title == "My changed title"
    assert not dialog.busy
    dialog.reject()


def test_export_uses_selected_language_and_saves_all_tracks(
    window: MainWindow,
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_genre = window.controller.disc.genre
    output = tmp_path / "album.cdt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a: (str(output), ""))
    show_cdt_export(window.controller)
    dialog = window.active_dialog
    assert isinstance(dialog, CdtExportDialog)
    assert len(dialog.value_selectors) == 1
    dialog.value_selectors[0].setCurrentIndex(1)
    qtbot.waitUntil(lambda: not dialog.busy and dialog.prepared is not None)
    dialog.language.setCurrentIndex(dialog.language.findData(0x21))
    qtbot.waitUntil(lambda: not dialog.busy and dialog.prepared is not None)
    assert dialog.prepared is not None and dialog.prepared.block.language == 0x21
    assert dialog.preview.toPlainText()
    dialog.save_button.click()
    qtbot.waitUntil(lambda: window.active_dialog is None)

    numbers = tuple(track.number for track in window.controller.disc.tracks)
    parsed = read_cdt(output, numbers, CancellationToken())
    assert parsed.blocks[0].language == 0x21
    assert {
        f.track for f in parsed.blocks[0].fields if f.track and f.name == "TITLE"
    } == set(numbers)
    assert window.controller.disc.genre == original_genre
    assert tuple(v for k, v in window.controller.disc.tags if k == "GENRE") == (
        "Jazz",
        "Instrumental",
    )


def test_charset_error_keeps_export_open_for_correction(
    window: MainWindow, qtbot: QtBot
) -> None:
    window.controller.disc.title = "日本語"
    show_cdt_export(window.controller)
    dialog = window.active_dialog
    assert isinstance(dialog, CdtExportDialog)
    dialog.value_selectors[0].setCurrentIndex(1)
    qtbot.waitUntil(lambda: not dialog.busy and bool(dialog.notice.text()))
    assert dialog.prepared is None and not dialog.save_button.isEnabled()
    dialog.encoding.setCurrentIndex(dialog.encoding.findData(0x80))
    dialog.language.setCurrentIndex(dialog.language.findData(0x69))
    qtbot.waitUntil(lambda: not dialog.busy and dialog.prepared is not None)
    assert dialog.prepared is not None and dialog.prepared.block.language == 0x69
    dialog.reject()


def test_dismissed_export_does_not_start_queued_review(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("A dismissed export must not start file work")

    dialog = CdtExportDialog(window.controller)
    monkeypatch.setattr(dialog.runner, "start", forbidden)
    dialog.reject()
    QCoreApplication.processEvents()
    assert not dialog.busy
    dialog.deleteLater()
