"""Provider acceptance preserves artwork roles and reviewed performance credits."""

import json
from dataclasses import replace
from pathlib import Path
from threading import Event, get_ident
from xml.etree import ElementTree as ET

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialogButtonBox
from pytestqt.qtbot import QtBot
from support.accuraterip_metadata import AccurateRipMetadataService, payload
from support.gd3 import ACCOUNT, Gd3Service, album, client, matches
from support.http import ScriptedTransport
from support.metadata_ui import (
    apply_and_reopen,
    choose,
    current_record,
    field_row,
    gd3_dialog,
)
from support.musicbrainz import png
from support.outputs import image_drive
from support.windows import table_item

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.application.metadata_artwork import metadata_artwork
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, DriveInfo
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.output import AlbumMetadata as OutputAlbum
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.planning import extraction_tags
from openaudiocopy.external.accuraterip.metadata_parser import parse_candidates
from openaudiocopy.external.gd3.soap import NAMESPACE, SOAP
from openaudiocopy.external.http import Request, Response
from openaudiocopy.library.model import AlbumMetadata, Artwork, DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.selection import changes, select_changes
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.metadata_login import GD3Login
from openaudiocopy.ui.workflows.metadata import MetadataDialog


@pytest.mark.parametrize("offline", [False, True])
@pytest.mark.parametrize("restore_draft", [False, True])
@pytest.mark.parametrize("accept_cover", [False, True])
def test_gd3_front_cover_preserves_other_saved_artwork(
    qtbot: QtBot,
    tmp_path: Path,
    offline: bool,
    restore_draft: bool,
    accept_cover: bool,
) -> None:
    dialog, transport = gd3_dialog(qtbot, tmp_path, offline=offline)
    dialog.use_cover.setChecked(accept_cover)
    dialog.review.select_all()
    if restore_draft:
        dialog.releases.clearSelection()
        choose(qtbot, dialog, 1)
        assert dialog.use_cover.isChecked() == accept_cover

    saved = apply_and_reopen(qtbot, dialog)
    expected = dialog.current.artwork
    if accept_cover:
        expected = (Artwork(png(), "image/png"), *expected[1:])
    assert saved.artwork == expected
    assert dialog.use_cover.text() == "Use this image as the front cover"
    if offline:
        assert not transport.requests
    else:
        assert len(transport.requests) == 2


def test_local_library_restores_its_complete_saved_artwork_set(
    qtbot: QtBot, tmp_path: Path
) -> None:
    resources = client(ScriptedTransport(Gd3Service()), tmp_path)
    service = MetadataService(tmp_path / "library.sqlite3", None)
    stored = service.save(current_record(), CancellationToken())
    current = replace(stored, artwork=(Artwork(png("white"), "image/png"),))
    dialog = MetadataDialog(
        image_drive().layout,
        current,
        service,
        metadata_artwork(resources),
        source_id="local",
        can_apply=lambda: True,
        offline=True,
    )
    qtbot.addWidget(dialog)
    dialog.start()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.use_cover.text() == "Use saved artwork (3 image(s))"
    dialog.use_cover.setChecked(True)

    assert apply_and_reopen(qtbot, dialog).artwork == stored.artwork


@pytest.mark.parametrize("action", ["title_only", "accept", "edit", "clear", "no_sort"])
def test_gd3_soloist_sort_values_follow_only_the_accepted_credit(
    qtbot: QtBot, tmp_path: Path, action: str
) -> None:
    dialog, _ = gd3_dialog(qtbot, tmp_path, include_sort=action != "no_sort")
    for row, change in enumerate(dialog.review.rows):
        selected = change.track == 1 and (
            change.field == "title"
            or (change.field == "tag:SOLOIST" and action != "title_only")
        )
        table_item(dialog.review, row, 0).setCheckState(
            Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked
        )
        if selected and change.field == "tag:SOLOIST":
            if action == "edit":
                table_item(dialog.review, row, 3).setText("Edited soloist")
            elif action == "clear":
                table_item(dialog.review, row, 3).setText("")

    expected = {
        "title_only": (("SOLOIST", "My soloist"), ("SOLOISTSORT", "Soloist, My")),
        "accept": (
            ("SOLOIST", "First"),
            ("SOLOIST", "Second"),
            ("SOLOISTSORT", "Sort First"),
            ("SOLOISTSORT", "Sort Second"),
        ),
        "edit": (("SOLOIST", "Edited soloist"),),
        "clear": (),
        "no_sort": (("SOLOIST", "First"), ("SOLOIST", "Second")),
    }[action]
    saved = apply_and_reopen(qtbot, dialog)
    assert saved.tracks[0].tags == expected
    assert saved.tracks[1].tags == dialog.current.tracks[1].tags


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
    from support.gd3 import matches

    from openaudiocopy.external.gd3.parser import parse_album, parse_matches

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
    controller.resources = ScriptedTransport(AccurateRipMetadataService()).client(
        tmp_path, "cache.sqlite3"
    )
    controller.select_metadata_provider("accuraterip")
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    for row, change in enumerate(dialog.review.rows):
        table_item(dialog.review, row, 0).setCheckState(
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
    class PausedTransport(ScriptedTransport[Gd3Service]):
        def __init__(self) -> None:
            super().__init__(Gd3Service())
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
                self.answer.album_response = Response(200, album(int(identifier.text)))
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
    table_item(dialog.review, title, 3).setText("My second edition")
    dialog.review.select_all()
    choose(qtbot, dialog, 0)
    qtbot.waitUntil(lambda: not dialog.busy)
    request_count = len(transport.requests)
    choose(qtbot, dialog, 1)
    assert table_item(dialog.review, title, 3).text() == "My second edition"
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
    transport = ScriptedTransport(Gd3Service())
    transport.answer.match_response = Response(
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
    transport.answer.match_response = Response(200, matches())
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


def account_rejected() -> Response:
    return Response(
        500,
        (
            f'<soap:Envelope xmlns:soap="{SOAP}"><soap:Body><soap:Fault>'
            "<faultcode>soap:Server</faultcode>"
            "<faultstring>Invalid username or password</faultstring>"
            "</soap:Fault></soap:Body></soap:Envelope>"
        ).encode(),
    )


def gd3_window(
    qtbot: QtBot, tmp_path: Path, transport: ScriptedTransport[Gd3Service]
) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "metadata/gd3/username": "saved-user",
            "metadata/gd3/password": "saved-secret",
        }
    )
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    controller = window.controller
    controller.load_drive(image_drive())
    controller.resources = client(transport, tmp_path)
    controller.select_metadata_provider("gd3")
    return window


def test_a_rejected_saved_gd3_account_is_asked_for_again_once(
    qtbot: QtBot, tmp_path: Path
) -> None:
    transport = ScriptedTransport(Gd3Service())
    transport.answer.match_response = account_rejected()
    window = gd3_window(qtbot, tmp_path, transport)
    controller = window.controller

    # The saved account searches without asking; GD3 rejects it.
    controller.execute("get_metadata")
    first = window.active_dialog
    assert isinstance(first, MetadataDialog)
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, GD3Login))
    assert b"saved-user" in transport.requests[0].body

    # Like EAC, the sign-in opens by itself, says why and keeps the username.
    login = window.active_dialog
    assert isinstance(login, GD3Login)
    assert login.username.text() == "saved-user"
    assert not login.password.text()
    assert "did not accept this account" in login.notice.text()
    assert "EAC compatibility mode" in login.notice.text()
    login.password.setText("still-wrong")
    login.accept()

    # A second rejection stays in the lookup window instead of asking again.
    second = window.active_dialog
    assert isinstance(second, MetadataDialog) and second is not first
    qtbot.waitUntil(lambda: not second.busy)
    assert window.active_dialog is second
    assert "did not accept this account" in second.status.text()
    assert b"still-wrong" in transport.requests[-1].body
    assert len(transport.requests) == 2

    # The saved account is unchanged; the sign-in lasts for this session only.
    assert controller.settings.get("metadata/gd3/password") == "saved-secret"
    assert controller.settings.path is not None
    assert "still-wrong" not in controller.settings.path.read_text()


def test_a_session_gd3_sign_in_gives_way_to_a_newly_saved_account(
    qtbot: QtBot, tmp_path: Path
) -> None:
    transport = ScriptedTransport(Gd3Service())
    window = gd3_window(qtbot, tmp_path, transport)
    controller = window.controller
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)

    # Signing in from the lookup window replaces the saved account.
    dialog.account.click()
    login = window.active_dialog
    assert isinstance(login, GD3Login)
    assert login.username.text() == "saved-user"
    login.username.setText("session-user")
    login.password.setText("session-secret")
    login.accept()
    replacement = window.active_dialog
    assert isinstance(replacement, MetadataDialog)
    qtbot.waitUntil(lambda: not replacement.busy)
    assert b"session-user" in transport.requests[-1].body
    replacement.reject()

    # Saving another account in GD3 Options ends that session sign-in.
    controller.settings.update(
        {
            "metadata/gd3/username": "new-user",
            "metadata/gd3/password": "new-secret",
        }
    )
    controller.execute("get_metadata")
    latest = window.active_dialog
    assert isinstance(latest, MetadataDialog)
    qtbot.waitUntil(lambda: not latest.busy)
    assert b"new-user" in transport.requests[-1].body


def source() -> tuple[DiscLayout, DiscRecord]:
    layout = DiscLayout(
        media_id="provider-review",
        tracks=(DiscTrack(1, SectorAddress(0), SectorAddress(20)),),
        lead_out=SectorAddress(20),
    )
    response = json.dumps(
        {
            "Artist": "Album One\rAlbum Two",
            "Album": "Proposed album",
            "tracks": [
                {
                    "TrackNumber": "1",
                    "Title": "Proposed title",
                    "Artist": "Singer\rGuest",
                }
            ],
        }
    ).encode()
    return layout, parse_candidates(response, layout)[0].record


def test_title_selection_does_not_replace_unchecked_native_artist_values() -> None:
    _, incoming = source()
    current = replace(
        incoming,
        metadata=AlbumMetadata(title="Old album", artist="Old album artist"),
        tags=(("ALBUMARTIST", "Old album artist"),),
        tracks=(
            replace(
                incoming.tracks[0],
                title="Old title",
                artist="Old track artist",
                tags=(("ARTIST", "Old track artist"),),
            ),
        ),
    )
    selected = tuple(
        change for change in changes(current, incoming) if change.field == "title"
    )
    accepted = select_changes(current, incoming, selected)

    assert accepted.metadata.title == "Proposed album"
    assert accepted.tracks[0].title == "Proposed title"
    assert accepted.metadata.artist == "Old album artist"
    assert accepted.tracks[0].artist == "Old track artist"
    assert accepted.tags == (("ALBUMARTIST", "Old album artist"),)
    assert accepted.tracks[0].tags == (("ARTIST", "Old track artist"),)


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_provider_artist_lists_reach_optical_encoding_unchanged(
    tmp_path: Path,
    mode: OutputMode,
) -> None:
    layout, record = source()
    plan = make_plan(
        DriveInfo("review", "Provider review", True),
        layout,
        (1,),
        {1: "Proposed title"},
        tmp_path,
        output_mode=mode,
        album=OutputAlbum("Proposed album", record.metadata.artist or ""),
        performers={1: record.tracks[0].artist or ""},
        tags=AudioTags(record.tags),
        track_tags={1: record.tracks[0].tags},
    )
    values = extraction_tags(plan, plan.output.files[0]).values
    assert tuple(value for name, value in values if name == "ALBUMARTIST") == (
        "Album One",
        "Album Two",
    )
    artists = ("Singer", "Guest")
    if mode == OutputMode.IMAGE:
        artists = ("Album One", "Album Two")
    assert tuple(value for name, value in values if name == "ARTIST") == artists


def test_display_edits_replace_only_the_edited_artist_group(tmp_path: Path) -> None:
    layout, record = source()
    track_tags = (
        *record.tracks[0].tags,
        ("ALBUMARTIST", "Conflicting track-level album artist"),
        ("COMPOSER", "First composer"),
        ("COMPOSER", "Second composer"),
    )
    plan = make_plan(
        DriveInfo("review", "Provider review", True),
        layout,
        (1,),
        {1: "Edited title"},
        tmp_path,
        album=OutputAlbum("Proposed album", record.metadata.artist or ""),
        performers={1: "Edited singer"},
        composers={1: "First composer; Second composer"},
        tags=AudioTags(record.tags),
        track_tags={1: track_tags},
    )
    values = extraction_tags(plan, plan.output.files[0]).values
    assert tuple(value for name, value in values if name == "ARTIST") == (
        "Edited singer",
    )
    assert tuple(value for name, value in values if name == "ALBUMARTIST") == (
        "Album One",
        "Album Two",
    )
    assert tuple(value for name, value in values if name == "COMPOSER") == (
        "First composer",
        "Second composer",
    )


@pytest.mark.parametrize("performer", ["", "Album One; Album Two"])
def test_track_without_separate_native_artist_values_inherits_album_list(
    tmp_path: Path,
    performer: str,
) -> None:
    layout, record = source()
    plan = make_plan(
        DriveInfo("review", "Provider review", True),
        layout,
        (1,),
        {1: "Title"},
        tmp_path,
        album=OutputAlbum("Proposed album", record.metadata.artist or ""),
        performers={1: performer},
        tags=AudioTags(record.tags),
    )
    values = extraction_tags(plan, plan.output.files[0]).values
    assert tuple(value for name, value in values if name == "ARTIST") == (
        "Album One",
        "Album Two",
    )


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_native_artist_lists_survive_actual_flac_publication(
    tmp_path: Path,
    mode: OutputMode,
) -> None:
    layout, record = source()
    drive = VirtualDrive(layout, MemoryPcm(bytes(20 * 588 * 4)))
    plan = make_plan(
        drive.info,
        layout,
        (1,),
        {1: "Proposed title"},
        tmp_path,
        output_mode=mode,
        album=OutputAlbum("Proposed album", record.metadata.artist or ""),
        performers={1: record.tracks[0].artist or ""},
        tags=AudioTags(record.tags),
        track_tags={1: record.tracks[0].tags},
        encodings=(OutputPreset(),),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    encoded = next(output for output in result.outputs if output.path.suffix == ".flac")
    values = read_metadata(encoded.path).tags
    assert tuple(value for name, value in values if name == "ALBUMARTIST") == (
        "Album One",
        "Album Two",
    )
    artists = ("Singer", "Guest")
    if mode == OutputMode.IMAGE:
        artists = ("Album One", "Album Two")
    assert tuple(value for name, value in values if name == "ARTIST") == artists
