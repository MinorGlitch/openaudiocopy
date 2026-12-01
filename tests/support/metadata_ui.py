"""Main windows and dialogs over scripted metadata services."""

from pathlib import Path
from xml.etree import ElementTree as ET

from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.application.metadata_artwork import metadata_artwork
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.gd3.provider import GD3Provider
from openaudiocopy.external.gd3.soap import NAMESPACE
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import Artwork, DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.metadata import MetadataDialog
from support.gd3 import ACCOUNT, Gd3Service, album, client
from support.http import ScriptedTransport
from support.musicbrainz import MusicBrainzService, png
from support.outputs import image_drive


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


def current_record() -> DiscRecord:
    layout = image_drive().layout
    return DiscRecord(
        tracks=tuple(
            TrackRecord(
                number=track.number,
                title="My title",
                start=track.start,
                duration=track.sectors,
                tags=(("SOLOIST", "My soloist"), ("SOLOISTSORT", "Soloist, My")),
            )
            for track in layout.tracks
        ),
        lead_out=layout.lead_out,
        artwork=tuple(
            Artwork(png(color), "image/png", role)
            for color, role in (
                ("blue", "front"),
                ("green", "back"),
                ("yellow", "booklet"),
            )
        ),
    )


def gd3_dialog(
    qtbot: QtBot,
    path: Path,
    *,
    offline: bool = False,
    include_sort: bool = True,
) -> tuple[MetadataDialog, ScriptedTransport[Gd3Service]]:
    transport = ScriptedTransport(Gd3Service())
    details = ET.fromstring(album())
    if include_sort:
        soloists = details.findall(f".//{{{NAMESPACE}}}Soloist")
        for soloist in soloists:
            name = soloist.find(f"{{{NAMESPACE}}}SoloistName")
            assert name is not None and name.text is not None
            ET.SubElement(soloist, f"{{{NAMESPACE}}}SoloistNameSort").text = (
                "Sort " + name.text
            )
    transport.answer.album_response = Response(200, ET.tostring(details))
    resources = client(transport, path)
    service = MetadataService(path / "library.sqlite3", GD3Provider(resources, ACCOUNT))
    current = service.save(current_record(), CancellationToken())
    layout = image_drive().layout

    if offline:
        cancel = CancellationToken()
        result = service.lookup(layout, current, cancel, mode=FetchMode.ONLINE)
        service.details(result.candidates[1], cancel, mode=FetchMode.ONLINE)
        transport.requests.clear()

    dialog = MetadataDialog(
        layout,
        current,
        service,
        metadata_artwork(resources),
        source_id="gd3",
        can_apply=lambda: True,
        offline=offline,
    )
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.start()
    qtbot.waitUntil(lambda: not dialog.busy)
    choose(qtbot, dialog, 1)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.selected_candidate is not None
    assert not dialog.selected_candidate.requires_details
    return dialog, transport


def apply_and_reopen(qtbot: QtBot, dialog: MetadataDialog) -> DiscRecord:
    dialog.apply()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.accepted_record is not None, dialog.status.text()
    assert dialog.service is not None
    return Library(dialog.service.library_path).get(dialog.accepted_record.identifier)


def window_for(
    qtbot: QtBot, tmp_path: Path
) -> tuple[MainWindow, ScriptedTransport[MusicBrainzService]]:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"metadata/musicbrainz/contact": "https://example.org/contact"})
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    drive = image_drive()
    window.controller.load_drive(drive)
    transport = ScriptedTransport(MusicBrainzService(drive.layout))
    window.controller.resources = transport.client(tmp_path)
    return window, transport
