"""Disc metadata keeps every artwork role through optical encoding plans."""

from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.library.model import Artwork
from openaudiocopy.ui.metadata_records import record_from_disc

from .helpers import png
from .test_provider_acceptance import apply_and_reopen, gd3_dialog
from .test_ui import window_for


def saved_artwork() -> tuple[Artwork, ...]:
    return tuple(
        Artwork(png(color), "image/png", role)
        for color, role in (
            ("blue", "front"),
            ("red", "front"),
            ("green", "back"),
            ("yellow", "booklet"),
            ("orange", "booklet"),
            ("purple", "other"),
        )
    )


def output_presets(*, embed: bool = True) -> tuple[OutputPreset, ...]:
    return (
        OutputPreset(embed_cover=embed),
        OutputPreset(
            identifier="mp3",
            name="MP3",
            settings=Mp3Settings(),
            embed_cover=embed,
        ),
    )


@pytest.mark.parametrize("image", [False, True])
@pytest.mark.parametrize("edit", ["unchanged", "replace", "remove"])
@pytest.mark.parametrize("embed", [False, True])
def test_flac_and_mp3_keep_artwork_roles_and_front_cover_edits(
    qtbot: QtBot,
    tmp_path: Path,
    image: bool,
    edit: str,
    embed: bool,
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    original = replace(
        record_from_disc(controller.disc, drive.layout, b""),
        artwork=saved_artwork(),
    )
    controller._apply_library_record(original)
    expected = list(zip((3, 3, 4, 5, 5, 0), original.artwork, strict=True))
    if edit == "replace":
        window.cover.set_cover(png("white"))
        expected = [(3, Artwork(png("white"), "image/png")), *expected[2:]]
    elif edit == "remove":
        window.cover.clear_cover()
        expected = expected[2:]
    controller.settings.update({}, outputs=output_presets(embed=embed))

    plan = controller._plan_output(tmp_path, image=image, compressed=True)
    assert [(picture.role, picture.data) for picture in plan.tags.pictures] == [
        (role, artwork.data) for role, artwork in expected
    ]
    assert len({picture.description for picture in plan.tags.pictures}) == len(expected)
    snapshot = record_from_disc(controller.disc, drive.layout, window.cover.data)
    assert snapshot.artwork == tuple(artwork for _, artwork in expected)
    assert controller.disc.artwork == original.artwork

    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == (2 if image else 4)
    assert not result.retained_audio
    expected_images = Counter((role, artwork.data) for role, artwork in expected)
    if not embed:
        expected_images.clear()
    for output in result.outputs:
        metadata = read_file_metadata(output.path)
        assert not metadata.warnings
        assert (
            Counter((picture.role, picture.data) for picture in metadata.tags.pictures)
            == expected_images
        )


@pytest.mark.parametrize("mode", list(OutputMode))
def test_every_disc_extraction_mode_receives_the_same_artwork(
    qtbot: QtBot, tmp_path: Path, mode: OutputMode
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    record = replace(
        record_from_disc(controller.disc, drive.layout, b""),
        artwork=saved_artwork(),
    )
    controller._apply_library_record(record)
    selection = None
    if mode == OutputMode.RANGE:
        selection = SampleRange(
            SampleFramePosition(3 * 588),
            SampleFramePosition(15 * 588),
        )
    plan = controller._plan_output(
        tmp_path,
        output_mode=mode,
        selection=selection,
        compressed=True,
    )
    assert [(picture.role, picture.data) for picture in plan.tags.pictures] == [
        (role, artwork.data)
        for role, artwork in zip((3, 3, 4, 5, 5, 0), record.artwork, strict=True)
    ]


def test_disabling_artwork_does_not_decode_unusable_images(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    controller.disc.artwork = (Artwork(b"unreadable back", "image/png", "back"),)
    window.cover.data = b"unreadable front"
    controller.settings.update({}, outputs=output_presets(embed=False))

    plan = controller._plan_output(tmp_path, compressed=True)
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == 4
    assert all(
        not read_file_metadata(output.path).tags.pictures for output in result.outputs
    )


@pytest.mark.parametrize("accept_cover", [False, True])
def test_provider_review_library_and_saved_encoding_queue_preserve_artwork(
    qtbot: QtBot, tmp_path: Path, accept_cover: bool
) -> None:
    service_path = tmp_path / "service"
    service_path.mkdir()
    dialog, _ = gd3_dialog(qtbot, service_path)
    dialog.review.select_all()
    dialog.use_cover.setChecked(accept_cover)
    saved = apply_and_reopen(qtbot, dialog)

    window_path = tmp_path / "window"
    window_path.mkdir()
    window, _ = window_for(qtbot, window_path)
    controller = window.controller
    controller._apply_library_record(saved)
    controller.settings.update({}, outputs=output_presets())
    plan = controller._plan_output(tmp_path, compressed=True)
    drive = controller.audio_drive
    assert drive is not None
    expected = Counter(
        (
            (3, png() if accept_cover else png("blue")),
            (4, png("green")),
            (5, png("yellow")),
        )
    )

    database = tmp_path / "queue.sqlite3"
    queue = EncodingQueue(database=database, workers=2)
    try:
        result = ExtractionJob(
            plan, drive, CancellationToken(), encoding_queue=queue
        ).run()
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert len(result.outputs) == 4
        for output in result.outputs:
            metadata = read_file_metadata(output.path)
            assert not metadata.warnings
            assert Counter((p.role, p.data) for p in metadata.tags.pictures) == expected
    finally:
        queue.close()

    reopened = EncodingQueue(database=database)
    try:
        snapshots = reopened.snapshots()
        assert len(snapshots) == 4
        assert all(task.status == EncodingStatus.COMPLETE for task in snapshots)
        assert all(
            task.request.tags.pictures == plan.tags.pictures for task in snapshots
        )
    finally:
        reopened.close()
