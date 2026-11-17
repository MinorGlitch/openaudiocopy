"""Replace only FLAC comments/pictures; retain every other metadata block verbatim."""

from io import BytesIO
from pathlib import Path

from mutagen.flac import Picture

from openaudiocopy.audiofiles.vorbis import (
    VorbisComments,
    read_comments,
    write_comments,
)
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.core.tagging.model import TagEdit
from openaudiocopy.images import inspect_image

from .links import relocate_picture_link
from .model import MAX_METADATA_BYTES, PrefixTags


def blocks(prefix: bytes) -> tuple[tuple[int, bytes], ...]:
    result = []
    position = 4
    while position < len(prefix):
        size = int.from_bytes(prefix[position + 1 : position + 4], "big")
        result.append(
            (prefix[position] & 127, prefix[position + 4 : position + 4 + size])
        )
        position += size + 4
    return tuple(result)


def inspect(path: Path) -> PrefixTags:
    with path.open("rb") as stream:
        if stream.read(4) != b"fLaC":
            raise ValueError("Choose a native FLAC file")
        prefix = bytearray(b"fLaC")
        while True:
            header = stream.read(4)
            if len(header) != 4:
                raise ValueError("Missing FLAC metadata header")
            size = int.from_bytes(header[1:], "big")
            if len(prefix) + 4 + size > MAX_METADATA_BYTES:
                raise ValueError("FLAC metadata exceeds 32 MiB")
            body = stream.read(size)
            if len(body) != size or header[0] & 127 == 127:
                raise ValueError("Invalid FLAC metadata block")
            prefix.extend(header + body)
            if header[0] & 128:
                break
        if not stream.read(1):
            raise ValueError("FLAC contains no audio")
    items = blocks(bytes(prefix))
    if not items or items[0][0] != 0 or len(items[0][1]) != 34:
        raise ValueError("FLAC STREAMINFO must be first")
    if (
        sum(kind == 0 for kind, _ in items) != 1
        or sum(kind == 4 for kind, _ in items) > 1
    ):
        raise ValueError("Duplicate FLAC metadata")
    info = int.from_bytes(items[0][1][10:18], "big")
    rate, frames = info >> 44, info & ((1 << 36) - 1)
    if not rate:
        raise ValueError("Invalid FLAC sample rate")
    tags = []
    pictures = []
    for kind, data in items:
        if kind == 4:
            tags.extend(
                (key.upper(), value) for key, value in read_comments(data).values
            )
        elif kind == 6:
            picture = Picture(data)
            pictures.append(AudioPicture(picture.data, picture.type, picture.desc))
    return PrefixTags(
        bytes(prefix),
        len(prefix),
        AudioTags(tuple(tags), tuple(pictures)),
        frames / rate,
    )


def update(original: PrefixTags, edit: TagEdit) -> bytes:
    if edit.empty:
        return original.prefix
    items = list(blocks(original.prefix))
    names = {field.name for field in edit.fields}
    if edit.fields:
        existing = next((data for kind, data in items if kind == 4), None)
        comment = (
            read_comments(existing)
            if existing is not None
            else VorbisComments(b"OpenAudioCopy", ())
        )
        kept = tuple((k, v) for k, v in comment.values if k.upper() not in names)
        changed = tuple(
            (field.name, value) for field in edit.fields for value in field.values
        )
        comment_data = write_comments(VorbisComments(comment.vendor, kept + changed))
        items = [(kind, comment_data if kind == 4 else data) for kind, data in items]
        if existing is None:
            items.append((4, comment_data))
    if edit.pictures is not None:
        items = [(kind, data) for kind, data in items if kind != 6]
        for artwork in edit.pictures:
            info = inspect_image(artwork.data)
            picture = Picture()
            picture.type, picture.desc, picture.data = (
                artwork.role,
                artwork.description,
                artwork.data,
            )
            picture.mime = info.media_type
            picture.width, picture.height = info.width, info.height
            picture.depth, picture.colors = info.depth, info.colors
            items.append((6, picture.write()))
    return _prefix(items)


def relocate_artwork(
    prefix: bytes, source: Path, destination: Path
) -> tuple[bytes, dict[int, bytes]]:
    items = []
    links = {}
    picture_index = 0
    for kind, data in blocks(prefix):
        if kind == 6:
            picture = Picture(data)
            if picture.mime == "-->":
                relocated = relocate_picture_link(picture.data, source, destination)
                if relocated != picture.data:
                    picture.data = relocated
                    data = picture.write()
                    links[picture_index] = relocated
            picture_index += 1
        items.append((kind, data))
    return (_prefix(items) if links else prefix), links


def _prefix(items: list[tuple[int, bytes]]) -> bytes:
    output = BytesIO(b"fLaC")
    output.seek(4)
    for index, (kind, data) in enumerate(items):
        if len(data) >= 1 << 24:
            raise ValueError("FLAC metadata block is too large")
        flag = 128 if index == len(items) - 1 else 0
        output.write(bytes((kind | flag,)) + len(data).to_bytes(3, "big") + data)
    prefix = output.getvalue()
    if len(prefix) > MAX_METADATA_BYTES:
        raise ValueError("FLAC metadata exceeds 32 MiB")
    return prefix
