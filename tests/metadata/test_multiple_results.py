"""Choosing similar editions, preserving drafts and applying the chosen identity."""

import copy
import json
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import QDialogButtonBox
from pytestqt.qtbot import QtBot

from openaudiocopy.external.musicbrainz.parser import parse_candidates
from openaudiocopy.library.repository import Library
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.widgets.drive import DrivePanel
from openaudiocopy.ui.workflows.metadata import MetadataDialog

from .helpers import RELEASE, FakeTransport, png
from .test_ui import window_for

SECOND_RELEASE = "33333333-3333-4333-8333-333333333333"
SECOND_RECORDING = "44444444-4444-4444-8444-444444444444"


def editions(transport: FakeTransport, *, same_release: bool = False) -> bytes:
    body = json.loads(transport.body)
    first = body["releases"][0]
    first.update(
        country="GB",
        barcode="0123456789012",
        disambiguation="Original edition",
        **{"label-info": [{"label": {"name": "North"}, "catalog-number": "N-01"}]},
    )
    first["media"][0]["format"] = "CD"
    second = copy.deepcopy(first)
    second.update(
        id=SECOND_RELEASE,
        date="2024-01-01",
        country="US",
        barcode="9876543210123",
        disambiguation="Remastered edition",
        **{"label-info": [{"label": {"name": "South"}, "catalog-number": "S-02"}]},
    )
    for track in second["media"][0]["tracks"]:
        track["title"] = f"Edition B track {track['position']}"
        track["recording"]["id"] = SECOND_RECORDING
    if same_release:
        second["media"][0]["position"] = 2
        first["media"].append(second["media"][0])
    else:
        body["releases"].append(second)
    return json.dumps(body).encode()


def start_lookup(
    qtbot: QtBot, tmp_path: Path, *, same_release: bool = False
) -> tuple[MetadataDialog, FakeTransport]:
    window, transport = window_for(qtbot, tmp_path)
    transport.body = editions(transport, same_release=same_release)
    window.controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    return dialog, transport


def choose(qtbot: QtBot, dialog: MetadataDialog, index: int) -> None:
    item = next(
        item
        for row in range(dialog.releases.rowCount())
        if (item := dialog.releases.item(row, 0)) is not None
        and item.data(Qt.ItemDataRole.UserRole) == index
    )
    dialog.releases.scrollToItem(item)
    qtbot.mouseClick(
        dialog.releases.viewport(),
        Qt.MouseButton.LeftButton,
        pos=dialog.releases.visualItemRect(item).center(),
    )
    assert dialog.selected_candidate is dialog.candidates[index]


def field_row(dialog: MetadataDialog, field: str, track: int = 0) -> int:
    return next(
        row
        for row, change in enumerate(dialog.review.rows)
        if change.field == field and change.track == track
    )


def test_multiple_editions_require_selection_and_sort_without_changing_identity(
    qtbot: QtBot, tmp_path: Path
) -> None:
    dialog, transport = start_lookup(qtbot, tmp_path)
    apply = dialog.buttons.button(QDialogButtonBox.StandardButton.Apply)
    assert dialog.releases.rowCount() == 2
    assert dialog.pages.currentIndex() == 0
    assert dialog.review.isHidden() or not dialog.review.isVisible()
    assert dialog.selected_candidate is None
    assert not apply.isEnabled() and not dialog.find_covers.isEnabled()
    assert not dialog.review.rows and dialog.preview.tracks.rowCount() == 0
    dialog.apply()
    dialog._find_covers()
    assert len(transport.requests) == 1
    assert Library(tmp_path / "library.sqlite3").count() == 0

    dialog.releases.sortItems(2, Qt.SortOrder.DescendingOrder)
    assert dialog.selected_candidate is None
    choose(qtbot, dialog, 1)
    assert apply.isEnabled()
    assert dialog.preview.tracks.rowCount() == 2
    track_title = dialog.preview.tracks.item(0, 1)
    assert track_title is not None and track_title.text() == "Edition B track 1"
    assert "9876543210123" in dialog.preview.details.text()
    assert "South / S-02" in dialog.preview.details.text()
    dialog.review_selected.click()
    assert dialog.pages.currentIndex() == 1
    dialog.pages.setCurrentIndex(0)
    dialog.releases.sortItems(2, Qt.SortOrder.AscendingOrder)
    assert dialog.selected_candidate is dialog.candidates[1]

    dialog.releases.clearSelection()
    assert dialog.selected_candidate is None and not apply.isEnabled()
    assert dialog.preview.tracks.rowCount() == 0
    dialog.apply()
    assert Library(tmp_path / "library.sqlite3").count() == 0
    choose(qtbot, dialog, 1)
    dialog.review.select_all()
    dialog.apply()
    qtbot.waitUntil(lambda: not dialog.busy)
    saved = dialog.accepted_record
    assert saved is not None
    assert saved.metadata.upc == "9876543210123"
    assert ("MUSICBRAINZ_ALBUMID", SECOND_RELEASE) in saved.tags
    assert ("MUSICBRAINZ_TRACKID", SECOND_RECORDING) in saved.tracks[0].tags
    assert Library(tmp_path / "library.sqlite3").get(saved.identifier) == saved


@pytest.mark.parametrize("same_release", [False, True])
def test_switching_results_preserves_each_draft_and_artwork(
    qtbot: QtBot, tmp_path: Path, same_release: bool
) -> None:
    dialog, transport = start_lookup(qtbot, tmp_path, same_release=same_release)
    choose(qtbot, dialog, 0)
    title = field_row(dialog, "title")
    artist = field_row(dialog, "artist")
    disc_number = field_row(dialog, "disc_number")
    dialog.review._cell(title, 3).setText("My first draft")
    dialog.review._cell(title, 0).setCheckState(Qt.CheckState.Checked)
    dialog.review._cell(artist, 0).setCheckState(Qt.CheckState.Unchecked)
    dialog.review._cell(disc_number, 3).setText("unfinished number")
    dialog.find_covers.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    dialog.preview_cover.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    first_art = dialog.selected_artwork
    first_choices = dialog.cover_choices
    assert first_art is not None
    dialog.use_cover.setChecked(False)

    choose(qtbot, dialog, 1)
    assert dialog.review._cell(field_row(dialog, "title"), 3).text() == "Lookup album"
    assert dialog.selected_artwork is None and not dialog.cover_choices
    dialog.review._cell(field_row(dialog, "title"), 3).setText("My second draft")
    dialog.review.select_all()
    # The same release's two discs share cover URLs; each draft still owns its choice.
    transport.image = png("blue")
    dialog.find_covers.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    dialog.preview_cover.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    second_art = dialog.selected_artwork
    assert second_art is not None
    dialog.use_cover.setChecked(True)
    request_count = len(transport.requests)

    choose(qtbot, dialog, 0)
    assert dialog.review._cell(title, 3).text() == "My first draft"
    assert dialog.review._cell(artist, 0).checkState() == Qt.CheckState.Unchecked
    assert dialog.review._cell(disc_number, 3).text() == "unfinished number"
    assert (
        dialog.selected_artwork == first_art and dialog.cover_choices == first_choices
    )
    assert not dialog.use_cover.isChecked()
    assert dialog.covers.currentIndex() == 0
    dialog.apply()
    assert not dialog.busy and dialog.accepted_record is None
    assert Library(tmp_path / "library.sqlite3").count() == 0

    choose(qtbot, dialog, 1)
    assert (
        dialog.review._cell(field_row(dialog, "title"), 3).text() == "My second draft"
    )
    assert dialog.selected_artwork == second_art and dialog.use_cover.isChecked()
    assert len(transport.requests) == request_count
    dialog.apply()
    qtbot.waitUntil(lambda: not dialog.busy)
    saved = dialog.accepted_record
    assert saved is not None
    assert saved.metadata.title == "My second draft"
    assert saved.metadata.disc_number == (2 if same_release else 1)
    assert saved.artwork == (second_art,)
    expected_release = RELEASE if same_release else SECOND_RELEASE
    assert ("MUSICBRAINZ_ALBUMID", expected_release) in saved.tags


def test_reopening_or_changing_toolbar_provider_does_not_reuse_old_drafts(
    qtbot: QtBot, tmp_path: Path
) -> None:
    dialog, transport = start_lookup(qtbot, tmp_path)
    choose(qtbot, dialog, 0)
    dialog.review._cell(field_row(dialog, "title"), 3).setText("Old draft")
    window = dialog.parent()
    assert isinstance(window, MainWindow)
    dialog.reject()
    window.drive.buttons["metadata"].click()
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.selected_candidate is None
    choose(qtbot, dialog, 0)
    assert dialog.review._cell(field_row(dialog, "title"), 3).text() == "Lookup album"
    dialog.reject()
    window.drive.provider_actions["local"].trigger()
    window.drive.buttons["metadata"].click()
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert not dialog.candidates and dialog.selected_candidate is None
    assert dialog.preview.tracks.rowCount() == 0
    assert not dialog.review.rows and dialog.selected_artwork is None
    assert len(transport.requests) == 1


def test_edition_details_keep_multiple_labels_and_missing_values(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, transport = window_for(qtbot, tmp_path)
    body = json.loads(editions(transport))
    first = body["releases"][0]
    first["label-info"].append({"label": None, "catalog-number": "ALT-001"})
    first["label-info"].append({"label": {"name": "Co-label"}})
    second = body["releases"][1]
    second.pop("label-info")
    second.pop("country")
    second["media"][0].pop("format")
    drive = window.controller.audio_drive
    assert drive is not None
    candidates = parse_candidates(json.dumps(body).encode(), drive.layout)
    assert [label.name for label in candidates[0].details.labels] == [
        "North",
        "",
        "Co-label",
    ]
    assert [label.catalogue_number for label in candidates[0].details.labels] == [
        "N-01",
        "ALT-001",
        "",
    ]
    assert candidates[1].details.country == candidates[1].details.format == ""
    assert candidates[1].details.labels == ()


def test_provider_arrow_has_a_separate_target_and_never_starts_lookup(
    qtbot: QtBot,
) -> None:
    panel = DrivePanel()
    qtbot.addWidget(panel)
    panel.show()
    commands: list[str] = []
    providers: list[str] = []
    panel.command_requested.connect(commands.append)
    panel.provider_selected.connect(providers.append)
    button = panel.buttons["metadata"]
    selector = panel.provider_selector
    assert selector.width() >= 24 and selector.height() == button.height()
    assert selector.iconSize().width() == 12
    assert not button.geometry().intersects(selector.geometry())
    menu = selector.menu()
    assert menu is not None
    visible: list[bool] = []

    def select_provider() -> None:
        visible.append(menu.isVisible())
        panel.provider_actions["local"].trigger()
        menu.close()

    QTimer.singleShot(50, select_provider)
    qtbot.mouseClick(
        selector, Qt.MouseButton.LeftButton, pos=QPoint(3, selector.height() // 2)
    )
    qtbot.waitUntil(lambda: bool(visible))
    assert visible == [True] and providers == ["local"]
    assert not commands
    qtbot.mouseClick(
        button,
        Qt.MouseButton.LeftButton,
        pos=QPoint(button.width() - 3, button.height() // 2),
    )
    assert commands == ["metadata"] and not menu.isVisible()
