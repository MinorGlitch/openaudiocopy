from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from mutagen.id3 import COMM, ID3, PRIV, TIT2
from support.tagging import ID3_INPUT, read_prefix_tags

from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.audiofiles.tagging import flac
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.id3 import Id3Version
from openaudiocopy.core.tagging.id3 import parse_tag, syncsafe, tag_header
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit


def test_selected_fields_keep_audio_and_all_other_metadata(tagged_file: Path) -> None:
    token = CancellationToken()
    before = read_prefix_tags(tagged_file)
    tail = tagged_file.read_bytes()[before.audio_start :]
    files = scan_files((tagged_file,), token)
    edit = TagEdit(
        (
            FieldEdit("TITLE", ("Changed",)),
            FieldEdit("GENRE", ("Rock", "Pop")),
            FieldEdit("COMMENT", ("Short", "A longer comment")),
        )
    )
    plan = prepare_changes(files, {tagged_file: edit}, token)
    result = apply_changes(plan, token)
    assert result.status == "Completed", result.error
    after = read_prefix_tags(tagged_file)
    assert tagged_file.read_bytes()[after.audio_start :] == tail
    assert edit.apply(before.tags) == after.tags
    assert not tuple(tagged_file.parent.glob(".oac-tags-*"))


def test_explicit_remove_and_empty_value_are_distinct(tagged_file: Path) -> None:
    token = CancellationToken()
    files = scan_files((tagged_file,), token)
    edit = TagEdit((FieldEdit("ARTIST", ()), FieldEdit("TITLE", ("",))), pictures=())
    if tagged_file.suffix == ".mp3":
        with pytest.raises(ValueError, match="Choose Remove field"):
            prepare_changes(files, {tagged_file: edit}, token)
        edit = TagEdit((FieldEdit("ARTIST", ()), FieldEdit("TITLE", ())), pictures=())
    result = apply_changes(prepare_changes(files, {tagged_file: edit}, token), token)
    assert result.status == "Completed", result.error
    after = read_prefix_tags(tagged_file).tags
    assert not after.pictures
    assert not any(key == "ARTIST" for key, _ in after.values)
    if tagged_file.suffix == ".flac":
        assert ("TITLE", "") in after.values
    else:
        assert not any(key == "TITLE" for key, _ in after.values)
    assert ("X-CUSTOM", "Keep me") in after.values


def test_no_changes_preserve_every_byte(tagged_file: Path) -> None:
    token = CancellationToken()
    before = tagged_file.read_bytes()
    result = apply_changes(
        prepare_changes(scan_files((tagged_file,), token), {}, token), token
    )
    assert result.status == "No changes"
    assert tagged_file.read_bytes() == before


def test_artwork_role_and_description_changes_preserve_image_and_audio_bytes(
    tagged_file: Path,
) -> None:
    token = CancellationToken()
    before = read_prefix_tags(tagged_file)
    audio = tagged_file.read_bytes()[before.audio_start :]
    pictures = (
        replace(before.tags.pictures[0], role=8, description="Performers"),
        before.tags.pictures[1],
    )
    edit = TagEdit(pictures=pictures)
    result = apply_changes(
        prepare_changes(scan_files((tagged_file,), token), {tagged_file: edit}, token),
        token,
    )
    assert result.status == "Completed", result.error
    after = read_prefix_tags(tagged_file)
    assert after.tags.pictures == pictures
    assert after.tags.values == before.tags.values
    assert tagged_file.read_bytes()[after.audio_start :] == audio


def test_unknown_blocks_and_frames_are_byte_preserved(tagged_file: Path) -> None:
    token = CancellationToken()
    original = read_prefix_tags(tagged_file)
    if tagged_file.suffix == ".flac":
        prefix = bytearray(original.prefix)
        position = 4
        while not prefix[position] & 128:
            position += 4 + int.from_bytes(prefix[position + 1 : position + 4], "big")
        prefix[position] &= 127
        extra = b"testprivate application bytes"
        prefix += bytes((128 | 2,)) + len(extra).to_bytes(3, "big") + extra
    else:
        document = ID3()
        document.add(
            COMM(
                encoding=3,
                lang="fra",
                desc="Mastering notes",
                text=["Keep this comment"],
            )
        )
        document.add(PRIV(owner="test", data=b"private bytes"))
        unknown = b"XZZZ" + syncsafe(5) + b"\0\0" + b"bytes"
        stream = BytesIO()
        document.save(stream, v2_version=4, v1=0, padding=lambda _: 0)
        data = (
            b"".join(parse_tag(original.prefix).frames)
            + b"".join(parse_tag(stream.getvalue()).frames)
            + unknown
        )
        prefix = tag_header(Id3Version.V2_4, len(data)) + data
    tagged_file.write_bytes(prefix + tagged_file.read_bytes()[original.audio_start :])
    before = read_prefix_tags(tagged_file)
    edit = TagEdit((FieldEdit("TITLE", ("New title",)),))
    plan = prepare_changes(
        scan_files((tagged_file,), token), {tagged_file: edit}, token
    )
    result = apply_changes(plan, token)
    assert result.status == "Completed", result.error
    after = read_prefix_tags(tagged_file)
    if tagged_file.suffix == ".flac":
        assert [(k, b) for k, b in flac.blocks(before.prefix) if k != 4] == [
            (k, b) for k, b in flac.blocks(after.prefix) if k != 4
        ]
    else:
        assert [b for b in parse_tag(before.prefix).frames if b[:4] != b"TIT2"] == [
            b for b in parse_tag(after.prefix).frames if b[:4] != b"TIT2"
        ]


@ID3_INPUT
@pytest.mark.parametrize("version", (3, 4))
def test_id3_version_and_repeated_values_survive_update(
    tagged_file: Path, version: int
) -> None:
    document = ID3()
    document.add(TIT2(encoding=1, text=["Old"]))
    document.save(tagged_file, v2_version=version)
    token = CancellationToken()
    edit = TagEdit(
        (
            FieldEdit("ARTIST", ("First", "Second")),
            FieldEdit("COMPOSER", ("Alice", "Bob")),
        )
    )
    result = apply_changes(
        prepare_changes(scan_files((tagged_file,), token), {tagged_file: edit}, token),
        token,
    )
    assert result.status == "Completed", result.error
    after = read_prefix_tags(tagged_file)
    assert after.prefix[3] == version
    assert [v for k, v in after.tags.values if k == "ARTIST"] == ["First", "Second"]
