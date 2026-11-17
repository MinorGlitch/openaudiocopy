"""Provider selection, deferred retrieval and reviewed native values stay aligned."""

import json
from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident
from xml.etree import ElementTree as ET

from outputs.helpers import image_drive
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialogButtonBox
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.accuraterip.metadata_parser import parse_candidates
from openaudiocopy.external.http import Request, Response
from openaudiocopy.library.model import AlbumMetadata, DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.selection import changes, select_changes
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.metadata_login import GD3Login
from openaudiocopy.ui.workflows.metadata import MetadataDialog

from .test_accuraterip_metadata import Transport as ARTransport
from .test_accuraterip_metadata import payload
from .test_gd3 import ACCOUNT, NAMESPACE, SOAP, Transport, album, client, matches
from .test_multiple_results import choose, field_row


def test_unchecked_native_fields_keep_their_raw_and_sort_tags() -> None:
    candidate = parse_candidates(json.dumps(payload()).encode(), image_drive().layout)[
        0
    ].record
    current = DiscRecord(
        metadata=AlbumMetadata(
            title="Old album", artist="Old album artist", publisher="Old label"
        ),
        tags=(
            ("ALBUMARTIST", "Old album artist"),
            ("ALBUMARTISTSORT", "Artist, Old"),
            ("LABEL", "Old label"),
        ),
        tracks=tuple(
            TrackRecord(
                number=number,
                title="Old title",
                artist="Old singer",
                composer="Old writer",
                tags=(
                    ("ARTIST", "Old singer"),
                    ("ARTISTSORT", "Singer, Old"),
                    ("COMPOSER", "Old writer"),
                ),
            )
            for number in (1, 2)
        ),
    )
    selected = tuple(
        change for change in changes(current, candidate) if change.field == "title"
    )
    accepted = select_changes(current, candidate, selected)
    assert accepted.tags == current.tags
    assert accepted.metadata.artist == "Old album artist"
    assert accepted.metadata.publisher == "Old label"
    assert all(
        track.tags == old.tags
        for track, old in zip(accepted.tracks, current.tracks, strict=True)
    )


def test_accepting_or_editing_a_name_preserves_or_replaces_its_repeated_values() -> (
    None
):
    candidate = parse_candidates(json.dumps(payload()).encode(), image_drive().layout)[
        0
    ].record
    candidate = replace(
        candidate,
        tags=(*candidate.tags, ("ALBUMARTISTSORT", "First, Artist")),
        tracks=tuple(
            replace(track, tags=(*track.tags, ("ARTISTSORT", "Singer")))
            for track in candidate.tracks
        ),
    )
    current = replace(
        candidate,
        metadata=AlbumMetadata(),
        tags=(),
        tracks=tuple(
            replace(track, artist="", composer="", tags=())
            for track in candidate.tracks
        ),
    )
    selected = tuple(
        change
        for change in changes(current, candidate)
        if change.field in ("artist", "composer")
    )
    accepted = select_changes(current, candidate, selected)
    assert tuple(pair for pair in accepted.tags if pair[0] == "ALBUMARTIST") == (
        ("ALBUMARTIST", "First Artist"),
        ("ALBUMARTIST", "Second Artist"),
    )
    assert tuple(pair for pair in accepted.tracks[0].tags if pair[0] == "COMPOSER") == (
        ("COMPOSER", "Writer One"),
        ("COMPOSER", "Writer Two"),
    )

    edited = select_changes(
        current,
        candidate,
        tuple(replace(change, proposed="My name") for change in selected),
    )
    assert edited.metadata.artist == "My name"
    assert edited.tags == (("ALBUMARTIST", "My name"),)
    assert edited.tracks[0].artist == edited.tracks[0].composer == "My name"
    assert edited.tracks[0].tags == (("ARTIST", "My name"), ("COMPOSER", "My name"))


def test_gd3_sort_names_follow_reviewed_names() -> None:
    from openaudiocopy.external.gd3.parser import parse_album, parse_matches

    from .test_gd3 import matches

    source = image_drive().layout
    candidate = parse_album(album(), parse_matches(matches(), source)[1], source).record
    candidate = replace(
        candidate, tags=(*candidate.tags, ("ALBUMARTISTSORT", "Artist, Album"))
    )
    current = replace(
        candidate,
        metadata=replace(candidate.metadata, artist="My artist"),
        tags=(("ALBUMARTISTSORT", "Artist, My"),),
    )
    selected = tuple(
        change for change in changes(current, candidate) if change.field == "title"
    )
    accepted = select_changes(current, candidate, selected)
    assert accepted.metadata.artist == "My artist"
    assert accepted.tags == current.tags


def test_ar_review_does_not_replace_unchecked_artist_values(
    qtbot: QtBot, tmp_path: Path
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    controller = window.controller
    controller.load_drive(image_drive())
    controller.disc.artist = "My album artist"
    controller.disc.tags = (("ALBUMARTIST", "My album artist"),)
    for track in controller.disc.tracks:
        track.artist = "My track artist"
        track.tags = (("ARTIST", "My track artist"),)
    controller.resources = ARTransport().client(tmp_path)
    controller.select_metadata_provider("accuraterip")
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    for row, change in enumerate(dialog.review.rows):
        dialog.review._cell(row, 0).setCheckState(
            Qt.CheckState.Checked
            if change.field == "title"
            else Qt.CheckState.Unchecked
        )
    dialog.apply()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert controller.disc.library_id is not None
    saved = Library(tmp_path / "library.sqlite3").get(controller.disc.library_id)
    assert saved.metadata.artist == "My album artist"
    assert saved.tags == (("ALBUMARTIST", "My album artist"),)
    assert all(track.tags == (("ARTIST", "My track artist"),) for track in saved.tracks)


def test_deferred_details_retry_drafts_and_apply_stay_on_the_selected_release(
    qtbot: QtBot, tmp_path: Path
) -> None:
    class PausedTransport(Transport):
        def __init__(self) -> None:
            super().__init__()
            self.release = Event()
            self.started = Event()
            self.fail_once = True
            self.worker_threads: list[int] = []

        def send(self, request: Request, cancel: CancellationToken) -> Response:
            self.worker_threads.append(get_ident())
            if b"RetrieveAlbum" in request.body:
                self.started.set()
                while not self.release.is_set():
                    cancel.wait(0.01)
                if self.fail_once:
                    self.fail_once = False
                    self.requests.append(request)
                    return Response(503, b"")
                identifier = ET.fromstring(request.body).find(
                    f".//{{{NAMESPACE}}}AlbumID"
                )
                assert identifier is not None and identifier.text is not None
                self.album_response = Response(200, album(int(identifier.text)))
            return super().send(request, cancel)

    transport = PausedTransport()
    settings = Preferences(tmp_path / "current.cfg")
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    controller = window.controller
    controller.load_drive(image_drive())
    controller.gd3_credentials = ACCOUNT
    controller.resources = client(transport, tmp_path)
    controller.select_metadata_provider("gd3")
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.selected_candidate is None
    choose(qtbot, dialog, 1)
    qtbot.waitUntil(transport.started.is_set)
    assert not dialog.buttons.button(QDialogButtonBox.StandardButton.Apply).isEnabled()
    alive: list[bool] = []
    QTimer.singleShot(0, lambda: alive.append(True))
    qtbot.waitUntil(lambda: bool(alive))
    transport.release.set()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.retry.isVisible()
    assert (
        dialog.selected_candidate is not None
        and dialog.selected_candidate.requires_details
    )
    dialog.retry.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert not dialog.selected_candidate.requires_details
    assert dialog.releases.candidate_index() == 1
    row = dialog.releases.currentRow()
    album_cell = dialog.releases.item(row, 0)
    date_cell = dialog.releases.item(row, 2)
    assert album_cell is not None and album_cell.text() == "Detailed album"
    assert date_cell is not None and date_cell.text() == "2020"
    title = field_row(dialog, "title")
    dialog.review._cell(title, 3).setText("My second edition")
    dialog.review.select_all()
    choose(qtbot, dialog, 0)
    qtbot.waitUntil(lambda: not dialog.busy)
    request_count = len(transport.requests)
    choose(qtbot, dialog, 1)
    assert dialog.review._cell(title, 3).text() == "My second edition"
    assert len(transport.requests) == request_count
    dialog.apply()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert controller.disc.title == "My second edition"
    assert controller.disc.artwork
    assert all(identifier != get_ident() for identifier in transport.worker_threads)
    assert controller.disc.library_id is not None
    saved = Library(tmp_path / "library.sqlite3").get(controller.disc.library_id)
    assert any(
        identifier.scheme == "gd3-album" and identifier.value == "456"
        for identifier in saved.identifiers
    )


def test_gd3_sign_in_can_be_corrected_after_an_account_failure(
    qtbot: QtBot, tmp_path: Path
) -> None:
    transport = Transport()
    transport.match_response = Response(
        500,
        (
            f'<soap:Envelope xmlns:soap="{SOAP}"><soap:Body><soap:Fault>'
            "<faultcode>soap:Server</faultcode>"
            "<faultstring>Incorrect password synthetic-secret</faultstring>"
            "</soap:Fault></soap:Body></soap:Envelope>"
        ).encode(),
    )
    settings = Preferences(tmp_path / "current.cfg")
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    controller = window.controller
    controller.load_drive(image_drive())
    controller.resources = client(transport, tmp_path)
    controller.select_metadata_provider("gd3")

    controller.execute("get_metadata")
    login = window.active_dialog
    assert isinstance(login, GD3Login)
    login.username.setText(ACCOUNT.username)
    login.password.setText(ACCOUNT.password)
    login.accept()
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert "account" in dialog.status.text()
    assert ACCOUNT.password not in dialog.status.text()
    assert dialog.account.isEnabled()
    assert not dialog.buttons.button(QDialogButtonBox.StandardButton.Apply).isEnabled()

    dialog.account.click()
    corrected_login = window.active_dialog
    assert isinstance(corrected_login, GD3Login)
    assert not corrected_login.password.text()
    assert controller.gd3_credentials is None
    corrected_login.username.setText("corrected-user")
    corrected_login.password.setText("corrected-secret")
    transport.match_response = Response(200, matches())
    corrected_login.accept()
    assert not corrected_login.password.text()

    replacement = window.active_dialog
    assert isinstance(replacement, MetadataDialog)
    assert replacement is not dialog
    qtbot.waitUntil(lambda: not replacement.busy)
    assert len(replacement.candidates) == 2
    assert controller.gd3_credentials is not None
    assert controller.gd3_credentials.username == "corrected-user"
    assert b"corrected-user" in transport.requests[-1].body
