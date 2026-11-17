"""Ogg Opus comments and pictures, leaving the header gain and audio unchanged."""

from pathlib import Path

from mutagen.oggopus import OggOpus, OggOpusVComment

from openaudiocopy.audiofiles.opus import inspect_opus
from openaudiocopy.audiofiles.vorbis import (
    VorbisComments,
    parse_comments,
    validate_comment_name,
    write_comments,
)
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.tagging.model import TagEdit

from .model import ContainerTags
from .pictures import decode_picture, encode_picture


def inspect(path: Path) -> ContainerTags:
    info = inspect_opus(path)
    comments, _ = parse_comments(info.comments)
    values = []
    pictures = []
    for name, value in comments.values:
        if name.upper() == "METADATA_BLOCK_PICTURE":
            pictures.append(decode_picture(value))
        else:
            values.append((name.upper(), value))
    return ContainerTags(
        tags=AudioTags(tuple(values), tuple(pictures)),
        duration=info.frames / 44100,
        byte_count=len(info.comments),
    )


def validate(tags: AudioTags) -> None:
    for name, _ in tags.values:
        validate_comment_name(name)
        if name.upper() == "METADATA_BLOCK_PICTURE":
            raise ValueError("Use the artwork controls for embedded pictures")
    for picture in tags.pictures:
        encode_picture(picture)


class _OpusComments(OggOpusVComment):
    # Mutagen's Vorbis dictionary rejects '~', a valid comment-name character.
    # Use our shared comment writer while retaining its Ogg page replacement.
    original_vendor: bytes = b"OpenAudioCopy"

    def write(self, framing: bool = False) -> bytes:
        return write_comments(VorbisComments(self.original_vendor, tuple(self)))


class _OpusFile(OggOpus):
    _Tags = _OpusComments


def update(path: Path, edit: TagEdit, *, replace_all: bool = False) -> None:
    comments, _ = parse_comments(inspect_opus(path).comments)
    document = _OpusFile(path)
    tags = document.tags
    assert isinstance(tags, _OpusComments)
    tags.original_vendor = comments.vendor
    tags[:] = _values(comments, edit, replace_all=replace_all)
    document.save()


def prepared_size(path: Path, edit: TagEdit) -> int:
    data = inspect_opus(path).comments
    comments, end = parse_comments(data)
    updated = VorbisComments(comments.vendor, tuple(_values(comments, edit)))
    return len(write_comments(updated)) + len(data) - end


def _values(
    comments: VorbisComments, edit: TagEdit, *, replace_all: bool = False
) -> list[tuple[str, str]]:
    changed = {field.name for field in edit.fields}
    if edit.pictures is not None:
        changed.add("METADATA_BLOCK_PICTURE")
    # Work with ordered pairs rather than dictionary access, preserving all
    # valid names and repeated values even when the library drops a name.
    values = (
        []
        if replace_all
        else [
            (name, value)
            for name, value in comments.values
            if name.upper() not in changed
        ]
    )
    values.extend(
        (field.name, value) for field in edit.fields for value in field.values
    )
    if edit.pictures is not None:
        values.extend(
            ("METADATA_BLOCK_PICTURE", encode_picture(p)) for p in edit.pictures
        )
    return values
