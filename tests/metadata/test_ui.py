"""Real Qt review, persistence and extraction integration using fake HTTP only."""

from dataclasses import replace
from pathlib import Path

import pytest
from outputs.helpers import image_drive
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot
from setup_helpers import make_setup

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.artwork import inspect_artwork
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.models.tracks import Column
from openaudiocopy.ui.settings import ConfigurationWizard
from openaudiocopy.ui.workflows.metadata import MetadataDialog

from .helpers import RECORDING, FakeTransport, png


@pytest.mark.parametrize("already_loaded", [False, True])
def test_local_review_preserves_all_metadata_and_artwork(
    qtbot: QtBot, tmp_path: Path, already_loaded: bool
) -> None:
    window, _transport = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    current = record_from_disc(controller.disc, drive.layout, b"")
    record = replace(
        current,
        metadata=replace(
            current.metadata,
            performer="Performer",
            conductor="Conductor",
            ensemble="Ensemble",
            publisher="Label",
            extended="Album notes",
            track_number_start=7,
            various_artists=True,
        ),
        tracks=tuple(replace(t, extended="Track notes") for t in current.tracks),
        artwork=(inspect_artwork(png()), inspect_artwork(png("blue"), role="back")),
    )
    library = Library(tmp_path / "library.sqlite3")
    library.save_metadata(record, CancellationToken())
    controller.select_metadata_provider("local")
    if already_loaded:
        controller._apply_library_record(record)
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    dialog.review.select_all()
    dialog.apply()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    saved = library.get(record.identifier)
    snapshot = record_from_disc(controller.disc, drive.layout, window.cover.data)
    assert saved.content_hash == record.content_hash
    assert snapshot.content_hash == record.content_hash
    assert controller.disc.various_artists is True
    assert controller.disc.first_track == 7
    assert window.model.data(window.model.index(0, Column.TRACK)) == "07"
    assert controller.workspaces.current.numbering.last == 8


def test_wizard_folder_choice_and_cddb_token_plan_output(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _transport = window_for(qtbot, tmp_path)
    settings = window.controller.settings
    wizard = ConfigurationWizard(service=make_setup(settings))
    qtbot.addWidget(wizard)
    wizard.filename.naming.setCurrentIndex(3)
    settings.update(wizard.pending_values())
    assert settings.get("naming/folder") == "%albumartist%/%albumtitle%"
    assert settings.get("naming/scheme") == "%tracknr2% - %title%"
    window.controller._plan_output(tmp_path)
    settings.update({"naming/scheme": "%cddbid% - %tracknr2%"})
    plan = window.controller._plan_output(tmp_path)
    assert plan.naming_metadata.disc_id == "04000002"
    assert [f.filename for f in plan.output.files] == [
        "04000002 - 01.wav",
        "04000002 - 02.wav",
    ]


def window_for(qtbot: QtBot, tmp_path: Path) -> tuple[MainWindow, FakeTransport]:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"metadata/musicbrainz/contact": "https://example.org/contact"})
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    drive = image_drive()
    window.controller.load_drive(drive)
    transport = FakeTransport(drive.layout)
    window.controller.resources = transport.client(tmp_path)
    return window, transport


def test_review_preserves_edits_then_encodes_selected_metadata_and_artwork(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, transport = window_for(qtbot, tmp_path)
    controller = window.controller
    controller.disc.title = "My album edit"
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.candidates
    title_row = next(
        i
        for i, row in enumerate(dialog.review.rows)
        if not row.track and row.field == "title"
    )
    assert dialog.review._cell(title_row, 0).checkState() == Qt.CheckState.Unchecked
    dialog._find_covers()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert len(transport.requests) == 2
    dialog._preview_cover()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.selected_artwork is not None
    assert controller.disc.genre == "" and window.cover.data == b""
    dialog.apply()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert controller.disc.title == "My album edit"
    assert controller.disc.genre == "Jazz; Fusion"
    assert controller.disc.tracks[0].title == "Lookup title 1"
    assert window.cover.data == transport.image
    library = Library(tmp_path / "library.sqlite3")
    identifier = library.list_discs()[0][0]
    saved = library.get(identifier)
    assert saved.artwork[0].data == transport.image
    assert ("MUSICBRAINZ_TRACKID", RECORDING) in saved.tracks[0].tags

    plan = controller._plan_output(tmp_path, compressed=True)
    drive = controller.audio_drive
    assert drive is not None
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    metadata = read_metadata(result.outputs[0].path)
    assert ("MUSICBRAINZ_TRACKID", RECORDING) in metadata.tags
    assert tuple(pair for pair in metadata.tags if pair[0] == "GENRE") == (
        ("GENRE", "Jazz"),
        ("GENRE", "Fusion"),
    )
    assert metadata.pictures == (transport.image,)


@pytest.mark.parametrize("action", ["cancel", "change_disc", "edit", "shutdown"])
def test_staged_metadata_cannot_mutate_unaccepted_or_changed_state(
    qtbot: QtBot, tmp_path: Path, action: str
) -> None:
    window, _transport = window_for(qtbot, tmp_path)
    window.controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    dialog.review.select_all()
    if action == "cancel":
        dialog.reject()
    elif action == "shutdown":
        window.close()
    else:
        if action == "change_disc":
            window.controller.load_drive(image_drive())
        else:
            window.controller.disc.title = "New edit"
        dialog.apply()
    assert window.controller.disc.genre == ""
    assert window.cover.data == b""
    assert Library(tmp_path / "library.sqlite3").count() == 0
