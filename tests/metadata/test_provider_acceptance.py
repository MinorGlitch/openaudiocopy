"""Provider acceptance preserves artwork roles and reviewed performance credits."""

from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from outputs.helpers import image_drive
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.application.metadata_artwork import metadata_artwork
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.gd3.provider import GD3Provider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import Artwork, DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.ui.workflows.metadata import MetadataDialog

from .helpers import png
from .test_gd3 import ACCOUNT, NAMESPACE, Transport, album, client
from .test_multiple_results import choose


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
) -> tuple[MetadataDialog, Transport]:
    transport = Transport()
    details = ET.fromstring(album())
    if include_sort:
        soloists = details.findall(f".//{{{NAMESPACE}}}Soloist")
        for soloist in soloists:
            name = soloist.find(f"{{{NAMESPACE}}}SoloistName")
            assert name is not None and name.text is not None
            ET.SubElement(soloist, f"{{{NAMESPACE}}}SoloistNameSort").text = (
                "Sort " + name.text
            )
    transport.album_response = Response(200, ET.tostring(details))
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
    resources = client(Transport(), tmp_path)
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
        dialog.review._cell(row, 0).setCheckState(
            Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked
        )
        if selected and change.field == "tag:SOLOIST":
            if action == "edit":
                dialog.review._cell(row, 3).setText("Edited soloist")
            elif action == "clear":
                dialog.review._cell(row, 3).setText("")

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
