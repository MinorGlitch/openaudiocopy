"""Default review must preserve imported values and existing native artwork."""

import io
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image
from pytestqt.qtbot import QtBot
from support.metadata_ui import window_for
from support.musicbrainz import png

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.library.model import Artwork
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.artwork import inspect_artwork
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.workflows.cd_information import CDInformationDialog
from openaudiocopy.ui.workflows.metadata import MetadataDialog


@pytest.mark.parametrize("editing", ["untouched", "view_only", "deliberate_defaults"])
def test_default_apply_distinguishes_unknown_values_from_deliberate_edits(
    qtbot: QtBot, tmp_path: Path, editing: str
) -> None:
    window, transport = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    current = record_from_disc(controller.disc, drive.layout, b"")
    assert current.metadata.disc_number is None
    assert current.metadata.disc_count is None
    assert current.metadata.various_artists is None
    record = replace(
        current,
        metadata=replace(
            current.metadata,
            title="Saved compilation",
            disc_number=2,
            disc_count=3,
            various_artists=True,
            category="jazz",
        ),
    )
    library = Library(tmp_path / "library.sqlite3")
    library.save_metadata(record, CancellationToken())
    controller.select_metadata_provider("local")

    if editing != "untouched":
        controller.execute("cd_information")
        information = window.active_dialog
        assert isinstance(information, CDInformationDialog)
        if editing == "deliberate_defaults":
            information.various_artists.setChecked(True)
            information.various_artists.setChecked(False)
        information.accept()
    if editing == "deliberate_defaults":
        window.cover.disc_count.setValue(3)
        window.cover.disc_number.setValue(2)
        window.cover.disc_number.setValue(1)
        window.cover.disc_count.setValue(1)

    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    dialog.apply()  # Default choices, without Use all proposed values.
    qtbot.waitUntil(lambda: window.active_dialog is None)
    saved = library.get(record.identifier)
    expected = (1, 1, False) if editing == "deliberate_defaults" else (2, 3, True)
    assert (
        saved.metadata.disc_number,
        saved.metadata.disc_count,
        saved.metadata.various_artists,
    ) == expected
    assert (
        controller.disc.disc_number,
        controller.disc.disc_count,
        controller.disc.various_artists,
    ) == expected
    assert saved.metadata.category == "jazz"
    assert library.count() == 1 and not transport.requests


def test_native_bmp_artwork_survives_lookup_and_default_apply(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, transport = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    bitmap = io.BytesIO()
    Image.new("RGB", (12, 12), "red").save(bitmap, format="BMP")
    native = (
        inspect_artwork(png("blue"), role="back"),
        Artwork(bitmap.getvalue(), "image/bmp", "front"),
        inspect_artwork(png("green")),
    )
    record = replace(
        record_from_disc(controller.disc, drive.layout, b""), artwork=native
    )
    library = Library(tmp_path / "library.sqlite3")
    library.save_metadata(record, CancellationToken())
    controller.select_metadata_provider("local")
    controller._apply_library_record(record)
    assert window.cover.data == bitmap.getvalue()
    snapshot = record_from_disc(controller.disc, drive.layout, window.cover.data)
    assert snapshot.artwork == native

    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    dialog.apply()
    qtbot.waitUntil(lambda: window.active_dialog is None)
    assert library.get(record.identifier).artwork == native
    assert not transport.requests

    window.cover.clear_cover()
    assert record_from_disc(controller.disc, drive.layout, b"").artwork == native[:1]
    window.cover.set_cover(png("white"))
    replacement = record_from_disc(controller.disc, drive.layout, window.cover.data)
    assert replacement.artwork == (inspect_artwork(png("white")), native[0])
