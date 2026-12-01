"""Nullable album numbering stays coherent through review, controls and extraction."""

from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.metadata_ui import window_for

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.planning.naming import album_values
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.library.repository import Library
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.workflows.metadata import MetadataDialog


@pytest.mark.parametrize(
    ("number", "total"), [(2, None), (None, 3), (None, None), (2, 3), (65535, None)]
)
def test_partial_numbering_survives_default_apply_and_flac_extraction(
    qtbot: QtBot, tmp_path: Path, number: int | None, total: int | None
) -> None:
    window, transport = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    original = record_from_disc(controller.disc, drive.layout, b"")
    original = replace(
        original,
        metadata=replace(original.metadata, disc_number=number, disc_count=total),
        tags=(("DISCNUMBER", "1"), ("DISCTOTAL", "1")),
    )
    library = Library(tmp_path / "library.sqlite3")
    library.save_metadata(original, CancellationToken())
    controller.select_metadata_provider("local")
    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    dialog.apply()
    qtbot.waitUntil(lambda: window.active_dialog is None)

    saved = library.get(original.identifier)
    snapshot = record_from_disc(controller.disc, drive.layout, b"")
    assert (saved.metadata.disc_number, saved.metadata.disc_count) == (number, total)
    assert (snapshot.metadata.disc_number, snapshot.metadata.disc_count) == (
        number,
        total,
    )
    assert (controller.disc.disc_number, controller.disc.disc_count) == (number, total)
    assert window.cover.disc_number.value() == (number or 0)
    assert window.cover.disc_count.value() == (total or 0)
    if number is None:
        assert window.cover.disc_number.text() == "Unknown"
    if total is None:
        assert window.cover.disc_count.text() == "Unknown"

    controller.execute("get_metadata")
    dialog = window.active_dialog
    assert isinstance(dialog, MetadataDialog)
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.candidates and not transport.requests
    dialog.reject()

    plan = controller._plan_output(tmp_path, compressed=True)
    assert (plan.naming_metadata.disc_number, plan.naming_metadata.disc_count) == (
        number,
        total,
    )
    values = album_values(plan.album, plan.naming_metadata, 2)
    assert values["cdnumber"] == (str(number) if number is not None else "")
    assert values["totalcds"] == (str(total) if total is not None else "")
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == 2 and not result.retained_audio
    expected = tuple(
        (key, str(value))
        for key, value in (("DISCNUMBER", number), ("DISCTOTAL", total))
        if value is not None
    )
    for output in result.outputs:
        tags = read_metadata(output.path).tags
        assert (
            tuple(pair for pair in tags if pair[0] in {"DISCNUMBER", "DISCTOTAL"})
            == expected
        )


def test_loading_unknown_total_replaces_old_state_and_controls_remain_editable(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    record = record_from_disc(controller.disc, drive.layout, b"")
    window.cover.disc_count.setValue(4)
    window.cover.disc_number.setValue(3)
    controller._apply_library_record(
        replace(
            record, metadata=replace(record.metadata, disc_number=2, disc_count=None)
        )
    )
    assert (controller.disc.disc_number, controller.disc.disc_count) == (2, None)
    assert (window.cover.disc_number.value(), window.cover.disc_count.value()) == (2, 0)
    window.cover.disc_number.setValue(7)
    assert controller.disc.disc_number == 7 and controller.disc.disc_count is None
    window.cover.disc_count.setValue(3)
    assert (controller.disc.disc_number, controller.disc.disc_count) == (3, 3)
    window.cover.disc_count.setValue(0)
    assert (controller.disc.disc_number, controller.disc.disc_count) == (3, None)
    window.cover.disc_number.setValue(0)
    assert (controller.disc.disc_number, controller.disc.disc_count) == (None, None)
