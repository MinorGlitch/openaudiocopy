"""Edit Tags writes MP3 tags with the same core writer as encoding."""

from pathlib import Path

import pytest
from mutagen.id3 import ID3
from support.tagging import ID3_INPUT, read_prefix_tags

from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.id3 import (
    DEFAULT_ID3,
    Id3Settings,
    Id3Text,
    Id3Version,
)
from openaudiocopy.core.tagging.id3 import (
    PictureFrame,
    TextFrame,
    UserTextFrame,
    id3v2_tag,
    parse_tag,
)
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from openaudiocopy.encoding.id3 import grouped_tags


def retag(path: Path, tag: bytes) -> bytes:
    """Replace the file's ID3v2 tag; the audio after it is returned."""
    audio = path.read_bytes()[read_prefix_tags(path).audio_start :]
    path.write_bytes(tag + audio)
    return audio


def edit(path: Path, change: TagEdit, settings: Id3Settings = DEFAULT_ID3) -> list[str]:
    cancel = CancellationToken()
    plan = prepare_changes(
        scan_files((path,), cancel), {path: change}, cancel, id3=settings
    )
    result = apply_changes(plan, cancel)
    assert result.status == "Completed", result.error
    return [note for change in plan.files for note in change.prepared.warnings]


@ID3_INPUT
@pytest.mark.parametrize("unsync", [False, True])
@pytest.mark.parametrize("version", list(Id3Version))
def test_every_version_is_edited_in_its_own_version(
    tagged_file: Path, version: Id3Version, unsync: bool
) -> None:
    audio = retag(
        tagged_file,
        id3v2_tag(
            (
                TextFrame("TIT2", ("Original",)),
                TextFrame("TPE1", ("One", "Two")),
                TextFrame("TRCK", ("3/18",)),
                UserTextFrame("KEEP", ("kept",)),
            ),
            version,
            unsynchronisation=unsync,
        ),
    )
    edit(tagged_file, TagEdit((FieldEdit("TITLE", ("Changed",)),)))

    after = read_prefix_tags(tagged_file)
    assert parse_tag(after.prefix).version == version
    tags = grouped_tags(after.tags.values)
    assert tags["TITLE"] == ("Changed",)
    assert tags["ARTIST"] == ("One", "Two")
    assert tags["TRACKNUMBER"] == ("3",) and tags["TRACKTOTAL"] == ("18",)
    assert tags["KEEP"] == ("kept",)
    assert tagged_file.read_bytes()[after.audio_start :] == audio


@ID3_INPUT
def test_a_track_total_edit_rewrites_the_shared_frame(tagged_file: Path) -> None:
    retag(
        tagged_file,
        id3v2_tag((TextFrame("TRCK", ("3/18",)),), Id3Version.V2_3),
    )
    edit(tagged_file, TagEdit((FieldEdit("TRACKTOTAL", ("20",)),)))
    assert str(ID3(tagged_file)["TRCK"]) == "3/20"


@ID3_INPUT
def test_a_file_without_id3v2_gets_the_id3_pages_version(tagged_file: Path) -> None:
    retag(tagged_file, b"")
    settings = Id3Settings(version=Id3Version.V2_4, text=Id3Text.UTF8)
    edit(tagged_file, TagEdit((FieldEdit("TITLE", ("Ωmega",)),)), settings)
    document = ID3(tagged_file)
    assert document.version[:2] == (2, 4)
    assert document["TIT2"].encoding == 3


@ID3_INPUT
def test_joined_values_are_noted_at_review(tagged_file: Path) -> None:
    retag(tagged_file, id3v2_tag((TextFrame("TIT2", ("x",)),), Id3Version.V2_3))
    settings = Id3Settings(separate_values=False)
    notes = edit(tagged_file, TagEdit((FieldEdit("ARTIST", ("One", "Two")),)), settings)
    assert any("joins repeated values with /" in note for note in notes)
    assert str(ID3(tagged_file)["TPE1"]) == "One/Two"


@ID3_INPUT
def test_pictures_are_replaced_through_the_shared_mapping(
    tagged_file: Path,
) -> None:
    from support.encoding import PNG

    from openaudiocopy.core.models.encoding import AudioPicture

    retag(
        tagged_file,
        id3v2_tag((PictureFrame(PNG, "image/png", 3, "Old"),), Id3Version.V2_3),
    )
    edit(
        tagged_file,
        TagEdit((), (AudioPicture(PNG, 4, "Back"),)),
    )
    pictures = read_prefix_tags(tagged_file).tags.pictures
    assert [(p.role, p.description) for p in pictures] == [(4, "Back")]


@ID3_INPUT
@pytest.mark.parametrize("version", list(Id3Version))
def test_lyrics_are_unsynchronised_lyrics_frames(
    tagged_file: Path, version: Id3Version
) -> None:
    retag(tagged_file, id3v2_tag((TextFrame("TIT2", ("x",)),), version))
    lyrics = "First line\nSecond líne"
    edit(tagged_file, TagEdit((FieldEdit("LYRICS", (lyrics,)),)))

    frame = "ULT" if version == Id3Version.V2_2 else "USLT"
    assert frame.encode() in read_prefix_tags(tagged_file).prefix
    document = ID3(tagged_file)
    assert document.getall("USLT")[0].text == lyrics
    tags = grouped_tags(read_prefix_tags(tagged_file).tags.values)
    assert tags["LYRICS"] == (lyrics,)

    # Edited again, the old lyrics frame is replaced, not kept beside.
    edit(tagged_file, TagEdit((FieldEdit("LYRICS", ("New",)),)))
    assert [f.text for f in ID3(tagged_file).getall("USLT")] == ["New"]
