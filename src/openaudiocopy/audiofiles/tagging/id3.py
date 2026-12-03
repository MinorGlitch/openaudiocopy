"""Edit an MP3's ID3v2 tag, keeping every frame the edit does not touch.

The tag is split and written by the core ID3 writer, in its own version
(ID3v2.2, v2.3 or v2.4). Edited fields become frames through the same mapping
encoding uses, and the file is read with the same reader, so Edit Tags and
encoding write MP3 tags alike. A file without an ID3v2 tag gets one in the ID3
Tag page's version. An ID3v1 tag at the end of the file is left unchanged.
"""

from io import BytesIO
from pathlib import Path
from typing import Protocol, cast

from mutagen.id3 import ID3
from mutagen.mp3 import MP3

from openaudiocopy.audiofiles.id3_fields import FRAME_FIELDS
from openaudiocopy.audiofiles.mp3 import id3_size
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.id3 import Id3Settings, Id3Version
from openaudiocopy.core.tagging.id3 import (
    MAJOR,
    V2_2_NAMES,
    CommentFrame,
    Frame,
    RawFrame,
    id3v2_tag,
    parse_tag,
    tag_header,
)
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from openaudiocopy.encoding.id3 import (
    grouped_tags,
    id3_values,
    native_frames,
    read_metadata,
)

from .id3_positions import relocate_audio_positions
from .model import MAX_METADATA_BYTES, PrefixTags


class _TextFrame(Protocol):
    text: list[object]
    desc: str
    lang: str


# Fields kept together in one frame, such as TRCK's "3/18".
PAIRS = (("TRACKNUMBER", "TRACKTOTAL"), ("DISCNUMBER", "DISCTOTAL"))
PICTURES = "picture"
V2_2_IDS = {short: long for long, short in V2_2_NAMES.items()}


def _frame_id(raw: bytes, version: Id3Version) -> str:
    if version == Id3Version.V2_2:
        return V2_2_IDS.get(raw[:3].decode("ascii"), raw[:3].decode("ascii"))
    return raw[:4].decode("ascii")


def _decode(raw: bytes, version: Id3Version) -> ID3:
    return ID3(
        BytesIO(tag_header(version, len(raw)) + raw), translate=False, load_v1=False
    )


def names_for(raw: bytes, version: Id3Version) -> frozenset[str]:
    """The native fields one existing frame holds."""
    identifier = _frame_id(raw, version)
    if identifier in ("TYER", "TDAT", "TIME", "TDRC"):
        return frozenset({"DATE"})
    for pair in PAIRS:
        if identifier == ("TRCK" if pair[0] == "TRACKNUMBER" else "TPOS"):
            return frozenset(pair)
    if identifier in FRAME_FIELDS:
        return frozenset({FRAME_FIELDS[identifier]})
    if identifier == "COMM":
        return frozenset({"COMMENT"})
    if identifier == "USLT":
        return frozenset({"LYRICS"})
    if identifier == "APIC":
        return frozenset({PICTURES})
    if identifier == "TXXX":
        for frame in _decode(raw, version).values():
            name = str(cast(_TextFrame, frame).desc).upper()
            if name and name.isprintable() and len(name.encode("utf-8")) <= 65536:
                return frozenset({name})
    return frozenset()


def inspect(path: Path) -> PrefixTags:
    with path.open("rb") as stream:
        size = id3_size(stream.read(10))
        stream.seek(0)
        prefix = stream.read(size)
        if len(prefix) != size:
            raise ValueError("Truncated ID3 tag")
        stream.seek(0, 2)
        legacy = False
        if stream.tell() >= 128:
            stream.seek(-128, 2)
            legacy = stream.read(3) == b"TAG"
    if prefix:
        parse_tag(prefix)
    tags, _ = read_metadata(path)
    warnings = []
    if legacy:
        if not prefix:
            warnings.append(
                "Existing ID3v1 fields will be copied into ID3v2 when tags are "
                "edited. The older ID3v1 tag remains unchanged."
            )
        else:
            warnings.append("The older ID3v1 tag remains unchanged; edits use ID3v2.")
    info = MP3(path).info
    if info is None:
        raise ValueError("MP3 contains no audio information")
    return PrefixTags(prefix, size, tags, info.length, tuple(warnings))


def _comments(
    items: tuple[bytes, ...], version: Id3Version, values: tuple[str, ...]
) -> list[Frame]:
    """Comments keep their existing frames' language and description."""
    existing = [
        cast(_TextFrame, frame)
        for raw in items
        if _frame_id(raw, version) == "COMM"
        for frame in _decode(raw, version).values()
    ]
    frames: list[Frame] = []
    position = 0
    for comment in existing:
        count = len(comment.text)
        for value in values[position : position + count]:
            frames.append(CommentFrame(value, str(comment.desc), str(comment.lang)))
        position += count
    used = {str(comment.desc) for comment in existing}
    for index, value in enumerate(values[position:], start=position):
        description = f"OAC comment {index + 1}"
        while description in used:
            description += "_"
        frames.append(CommentFrame(value, description))
    return frames


def update(
    original: PrefixTags, edit: TagEdit, settings: Id3Settings
) -> tuple[bytes, AudioTags, tuple[str, ...]]:
    """The new tag, the values a reader will find in it, and review notes."""
    expected = edit.apply(original.tags)
    if edit.empty:
        return original.prefix, expected, ()

    # A new ID3v2 tag takes precedence over ID3v1 in ordinary readers. Carry all
    # untouched legacy fields forward so a title edit does not hide the album.
    if not original.prefix and original.tags.values:
        edited = {field.name for field in edit.fields}
        inherited = tuple(
            FieldEdit(name, values)
            for name, values in grouped_tags(original.tags.values).items()
            if name not in edited
        )
        edit = TagEdit(inherited + edit.fields, edit.pictures)

    if any(value == "" for field in edit.fields for value in field.values):
        raise ValueError(
            "MP3 text values cannot be empty. Choose Remove field instead."
        )
    parsed = parse_tag(original.prefix) if original.prefix else None
    version = (
        parsed.version if parsed is not None else settings.version or Id3Version.V2_3
    )
    items = parsed.frames if parsed is not None else ()

    # A pair is rewritten together, the half not edited keeping its value.
    changes = {field.name: field.values for field in edit.fields}
    rebuilt = set(changes)
    for pair in PAIRS:
        if rebuilt & set(pair):
            rebuilt |= set(pair)
    if edit.pictures is not None:
        rebuilt.add(PICTURES)
    kept = tuple(raw for raw in items if not names_for(raw, version) & rebuilt)

    current = grouped_tags(original.tags.values)
    # In the edit's order, then the other half of an edited pair.
    order = [*changes, *(name for name in sorted(rebuilt) if name not in changes)]
    values = tuple(
        (name, value)
        for name in order
        if name not in (PICTURES, "COMMENT")
        for value in changes.get(name, current.get(name, ()))
    )
    edited = Id3Settings(
        version=version,
        text=settings.text,
        track_total=settings.track_total,
        padding_kb=settings.padding_kb,
        unsynchronisation=settings.unsynchronisation,
        separate_values=settings.separate_values,
        cover=True,
    )
    frames = native_frames(values, edit.pictures or (), edited)
    if "COMMENT" in changes:
        frames += _comments(items, version, changes["COMMENT"])

    notes: tuple[str, ...] = ()
    readable = id3_values(expected.values, version, separate=settings.separate_values)
    if readable != grouped_tags(expected.values):
        notes = (
            f"ID3v{version} holds a date as a year or a full date"
            + ("" if settings.separate_values else ", and joins repeated values with /")
            + ".",
        )
        expected = AudioTags(
            tuple((name, value) for name, field in readable.items() for value in field),
            expected.pictures,
        )
    return _assemble(kept, frames, edited, original.audio_start), expected, notes


def _assemble(
    kept: tuple[bytes, ...], frames: list[Frame], settings: Id3Settings, old_start: int
) -> bytes:
    """Write the tag, moving kept chapter and seek positions with the audio.

    The positions depend on the tag's final length, so the tag is written
    again until its length no longer changes.
    """
    version = settings.version
    assert version is not None
    new_start = old_start
    for _ in range(4):
        relocated = [
            RawFrame(
                relocate_audio_positions(
                    raw,
                    MAJOR[version],
                    old_audio_start=old_start,
                    new_audio_start=new_start,
                )
            )
            for raw in kept
        ]
        tag = id3v2_tag(
            [*relocated, *frames],
            version,
            text=settings.text,
            padding=settings.padding_kb * 1024,
            unsynchronisation=settings.unsynchronisation,
            separate_values=settings.separate_values,
        )
        if len(tag) > MAX_METADATA_BYTES:
            raise ValueError("ID3 metadata exceeds 32 MiB")
        if len(tag) == new_start:
            return tag
        new_start = len(tag)
    raise ValueError("Could not place the audio positions in the new ID3 tag")
