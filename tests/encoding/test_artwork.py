"""Shared image preparation, codec limits and byte-exact embedded artwork."""

import io
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image
from pytestqt.qtbot import QtBot
from support.encoding import decode, pcm, pcm_input
from support.metadata_ui import window_for
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset, front_cover
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder, validate_metadata
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.library.model import Artwork
from openaudiocopy.ui.metadata_records import record_from_disc


def picture_bytes(format: str, mode: str = "RGB") -> bytes:
    stream = io.BytesIO()
    picture = Image.new(mode, (12, 9))
    if mode == "P":
        picture.putpalette(
            [channel for value in range(256) for channel in (value,) * 3]
        )
    picture.save(stream, format=format)
    return stream.getvalue()


@pytest.mark.parametrize(
    ("format", "mode", "mime"),
    [
        ("JPEG", "RGB", "image/jpeg"),
        ("PNG", "RGBA", "image/png"),
        ("PNG", "P", "image/png"),
        ("BMP", "RGB", "image/bmp"),
        ("BMP", "1", "image/bmp"),
        ("BMP", "P", "image/bmp"),
        ("GIF", "P", "image/gif"),
        ("WEBP", "RGBA", "image/webp"),
    ],
)
def test_native_artwork_formats_encode_with_explicit_image_properties(
    tmp_path: Path, format: str, mode: str, mime: str
) -> None:
    picture = picture_bytes(format, mode)
    preset = OutputPreset()
    metadata = prepare_metadata(AudioTags(pictures=front_cover(picture)), preset)
    assert metadata.pictures
    assert metadata.pictures[0].data == picture
    assert metadata.pictures[0].info.media_type == mime
    source = pcm_input(tmp_path)
    output = tmp_path / "audio.flac"
    encode_flac(
        source.path,
        output,
        source.digest,
        metadata,
        preset,
        resolve_encoder(preset, CancellationToken()),
        CancellationToken(),
        lambda _state, _done: None,
    )
    encoded = read_metadata(output)
    assert encoded.pictures == (picture,)
    assert encoded.picture_info[0].media_type == mime
    assert (encoded.picture_info[0].width, encoded.picture_info[0].height) == (12, 9)
    if format == "BMP":
        assert encoded.picture_info[0].depth == {"RGB": 24, "P": 8, "1": 1}[mode]
        assert encoded.picture_info[0].colors == {"RGB": 0, "P": 256, "1": 2}[mode]
    assert decode(output) == pcm()


@pytest.mark.parametrize("stored_type", ["image/bmp", "application/octet-stream"])
def test_imported_bmp_survives_native_record_to_complete_flac_outputs(
    qtbot: QtBot, tmp_path: Path, stored_type: str
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    picture = picture_bytes("BMP")
    record = replace(
        record_from_disc(controller.disc, drive.layout, b""),
        artwork=(Artwork(data=picture, media_type=stored_type),),
    )
    controller._apply_library_record(record)
    plan = controller._plan_output(tmp_path, compressed=True)
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == 2
    assert not result.retained_audio and not list(tmp_path.rglob("*.pcm"))
    for output in result.outputs:
        metadata = read_metadata(output.path)
        assert metadata.pictures == (picture,)
        assert metadata.picture_info[0].media_type == "image/bmp"
    assert controller.disc.artwork == record.artwork


def test_bad_artwork_fails_preflight_before_opening_the_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    opened: list[bool] = []

    def open_drive(*args: object, **kwargs: object) -> None:
        del args, kwargs
        opened.append(True)
        raise AssertionError("Audio must not be read before artwork validation")

    monkeypatch.setattr(type(drive), "open", open_drive)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        tags=AudioTags(pictures=front_cover(b"bad image")),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.FAILED and result.failure is not None
    assert "cover artwork" in result.failure.message.lower()
    assert not opened and result.directory is None
    assert not result.outputs and not result.retained_audio


def test_metadata_preparation_omits_disabled_fields_without_decoding_artwork() -> None:
    metadata = prepare_metadata(
        AudioTags(
            values=(("GENRE", "one"), ("GENRE", "two")),
            pictures=front_cover(b"unreadable"),
        ),
        OutputPreset(write_tags=False, embed_cover=False),
    )
    assert metadata.values == () and not metadata.pictures


def test_flac_block_limit_is_separate_from_shared_native_artwork_preparation() -> None:
    # A valid low-resolution BMP with permitted trailing data can exceed FLAC's
    # picture block capacity while remaining inside native image limits.
    data = picture_bytes("BMP") + bytes(16 * 1024 * 1024)
    tags = AudioTags(pictures=front_cover(data))
    metadata = prepare_metadata(tags, OutputPreset())
    assert metadata.pictures and metadata.pictures[0].data == data
    with pytest.raises(EncoderError, match="FLAC picture block limit"):
        validate_metadata(metadata)
    without_art = prepare_metadata(tags, OutputPreset(embed_cover=False))
    validate_metadata(without_art)
    assert not without_art.pictures
