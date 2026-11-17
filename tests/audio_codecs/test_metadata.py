import io
from pathlib import Path

import pytest
from mutagen.mp4 import MP4, MP4FreeForm
from PIL import Image

from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.audiofiles.tagging.adapter import inspect_tags
from openaudiocopy.audiofiles.tagging.container_writer import compressed_hash
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags, OutputPreset
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from openaudiocopy.encoding.id3 import grouped_tags

from .helpers import decode, encode, pcm
from .test_adapters import ALAC, OPUS


def artwork(format: str, role: int, description: str) -> AudioPicture:
    data = io.BytesIO()
    Image.new("RGB", (8, 6), (17, 135, 212)).save(data, format=format)
    return AudioPicture(data.getvalue(), role=role, description=description)


def repeated_tags() -> AudioTags:
    return AudioTags(
        values=(
            ("ARTIST", "Artist One"),
            ("ARTIST", "Artist Two"),
            ("COMPOSER", "First"),
            ("COMPOSER", "Second"),
            ("GENRE", "Rock"),
            ("GENRE", "Alternative"),
            ("COMMENT", "Line one\nLine two"),
            ("COMMENT", "Another comment"),
            ("TRACKNUMBER", "2"),
            ("TRACKTOTAL", "12"),
            ("DISCNUMBER", "1"),
            ("DISCTOTAL", "3"),
            ("CUSTOM~FIELD", "Custom"),
            ("COMPILATION", "1"),
        ),
        pictures=(artwork("BMP", 3, "Front"), artwork("PNG", 4, "Back")),
    )


@pytest.mark.parametrize("preset", [ALAC, OPUS], ids=["alac", "opus"])
def test_repeated_tags_artwork_and_targeted_edits(
    tmp_path: Path, preset: OutputPreset
) -> None:
    path = tmp_path / ("audio" + preset.extension)
    tags = repeated_tags()
    encode(path, preset, pcm(), tags)
    token = CancellationToken()
    original_audio = compressed_hash(path, token)
    original_pcm = decode(path)
    stored = inspect_tags(path).tags
    assert grouped_tags(stored.values) == grouped_tags(tags.values)
    assert stored.pictures == tags.pictures
    edit = TagEdit(
        (
            FieldEdit("TITLE", ("New title",)),
            FieldEdit("GENRE", ("Changed", "Repeated")),
        )
    )
    result = apply_changes(
        prepare_changes(scan_files((path,), token), {path: edit}, token), token
    )
    assert result.status == "Completed", result.error
    assert compressed_hash(path, token) == original_audio
    assert decode(path) == original_pcm
    after = inspect_tags(path).tags
    assert grouped_tags(after.values) == grouped_tags(edit.apply(tags).values)
    assert after.pictures == tags.pictures


def test_mp4_lowercase_freeform_is_replaced_without_duplicate_values(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audio.m4a"
    encode(path, ALAC, pcm(588))
    document = MP4(path)
    document["----:com.apple.iTunes:custom"] = [MP4FreeForm(b"Previous")]
    document.save()
    token = CancellationToken()
    edit = TagEdit((FieldEdit("CUSTOM", ("Updated",)),))
    result = apply_changes(
        prepare_changes(scan_files((path,), token), {path: edit}, token), token
    )
    assert result.status == "Completed", result.error
    assert grouped_tags(inspect_tags(path).tags.values)["CUSTOM"] == ("Updated",)


def test_mp4_numbering_retains_padding_and_native_numbers(tmp_path: Path) -> None:
    path = tmp_path / "audio.m4a"
    tags = AudioTags(
        (
            ("TRACKNUMBER", "02"),
            ("TRACKTOTAL", "012"),
            ("DISCNUMBER", "01"),
            ("DISCTOTAL", "03"),
        )
    )
    encode(path, ALAC, pcm(588), tags)
    assert grouped_tags(inspect_tags(path).tags.values) == grouped_tags(tags.values)
    document = MP4(path)
    assert document["trkn"] == [(2, 12)]
    assert document["disk"] == [(1, 3)]


def test_mp4_non_ascii_numbering_remains_text(tmp_path: Path) -> None:
    path = tmp_path / "audio.m4a"
    tags = AudioTags((("TRACKNUMBER", "²"),))
    encode(path, ALAC, pcm(588), tags)
    assert inspect_tags(path).tags.values == tags.values


@pytest.mark.parametrize("preset", [ALAC, OPUS], ids=["alac", "opus"])
def test_prepared_artwork_counts_actual_container_size(
    tmp_path: Path, preset: OutputPreset
) -> None:
    from openaudiocopy.audiofiles.tagging.adapter import prepare_tags
    from openaudiocopy.audiofiles.tagging.model import MAX_METADATA_BYTES

    path = tmp_path / ("audio" + preset.extension)
    encode(path, preset, pcm(588))
    data = io.BytesIO()
    Image.new("RGB", (1700, 1700), (11, 80, 130)).save(data, format="BMP")
    picture = AudioPicture(data.getvalue())
    assert len(picture.data) > 8 * 1024 * 1024
    original = inspect_tags(path)
    edit = TagEdit(pictures=(picture,))
    prepared = prepare_tags(path, path, original, edit)
    assert prepared.byte_count < MAX_METADATA_BYTES
    token = CancellationToken()
    result = apply_changes(
        prepare_changes(scan_files((path,), token), {path: edit}, token), token
    )
    assert result.status == "Completed", result.error
    assert inspect_tags(path).tags.pictures == (picture,)
    # Replacing the picture again must not count both the old and new image.
    replaced = prepare_tags(path, path, inspect_tags(path), edit)
    assert replaced.byte_count < 16 * 1024 * 1024
