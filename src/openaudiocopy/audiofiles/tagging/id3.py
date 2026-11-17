"""Edit ID3 fields, preserving other frames and updating audio byte positions."""

from io import BytesIO
from pathlib import Path
from typing import Protocol, cast

from mutagen.id3 import APIC, COMM, ID3, TXXX, Frames
from mutagen.mp3 import MP3

from openaudiocopy.audiofiles.id3_fields import FRAME_FIELDS, TEXT_FRAMES
from openaudiocopy.audiofiles.mp3 import id3_size
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from openaudiocopy.encoding.id3 import grouped_tags, read_metadata
from openaudiocopy.images import inspect_image

from .id3_positions import relocate_audio_positions
from .model import MAX_METADATA_BYTES, PrefixTags


class PictureFrame(Protocol):
    data: bytes
    type: int
    desc: str


def sync_size(value: int) -> bytes:
    return bytes((value >> shift & 127) for shift in (21, 14, 7, 0))


def header(version: int, size: int) -> bytes:
    return b"ID3" + bytes((version, 0, 0)) + sync_size(size)


def frames(prefix: bytes) -> tuple[bytes, ...]:
    if not prefix:
        return ()
    if prefix[3] not in (3, 4) or prefix[4:6] != b"\0\0":
        raise ValueError("Tag editing supports ID3v2.3/2.4 without tag-level flags")
    result = []
    position = 10
    while position < len(prefix) and prefix[position] != 0:
        raw = prefix[position : position + 10]
        if len(raw) != 10 or any(not (48 <= c <= 57 or 65 <= c <= 90) for c in raw[:4]):
            raise ValueError("Invalid ID3 frame header")
        if prefix[3] == 4:
            if any(c & 128 for c in raw[4:8]):
                raise ValueError("Invalid ID3 frame size")
            size = sum(
                c << shift for c, shift in zip(raw[4:8], (21, 14, 7, 0), strict=True)
            )
        else:
            size = int.from_bytes(raw[4:8], "big")
        end = position + 10 + size
        if end > len(prefix):
            raise ValueError("Truncated ID3 frame")
        result.append(prefix[position:end])
        position = end
    if any(prefix[position:]):
        raise ValueError("Invalid ID3 padding")
    return tuple(result)


def decode(raw: bytes, version: int) -> ID3:
    return ID3(BytesIO(header(version, len(raw)) + raw), translate=False, load_v1=False)


def name_for(raw: bytes, version: int) -> str | None:
    identifier = raw[:4].decode("ascii")
    names = dict(FRAME_FIELDS)
    if version == 3:
        names["TYER"] = "DATE"
    if identifier in names:
        return names[identifier]
    if identifier == "COMM":
        return "COMMENT"
    if identifier == "TXXX":
        document = decode(raw, version)
        for frame in document.values():
            name = str(frame.desc).upper()
            if name and name.isprintable() and len(name.encode("utf-8")) <= 65536:
                return name
    return None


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
    tags = []
    pictures = []
    version = prefix[3] if prefix else 4
    for raw in frames(prefix):
        key = name_for(raw, version)
        document = decode(raw, version)
        for frame in document.values():
            if isinstance(frame, APIC):
                picture = cast(PictureFrame, frame)
                pictures.append(
                    AudioPicture(picture.data, int(picture.type), picture.desc)
                )
            elif key is not None:
                tags.extend((key, str(value)) for value in frame.text)
    warnings = []
    if legacy:
        if not prefix:
            tags = list(read_metadata(path)[0].values)
            warnings.append(
                "Existing ID3v1 fields will be copied into ID3v2 when tags are "
                "edited. The older ID3v1 tag remains unchanged."
            )
        else:
            warnings.append("The older ID3v1 tag remains unchanged; edits use ID3v2.")
    info = MP3(path).info
    if info is None:
        raise ValueError("MP3 contains no audio information")
    return PrefixTags(
        prefix,
        size,
        AudioTags(tuple(tags), tuple(pictures)),
        info.length,
        tuple(warnings),
    )


def encode(document: ID3, version: int) -> bytes:
    result = []
    for frame in document.values():
        single = ID3()
        single.add(frame)
        stream = BytesIO()
        single.save(stream, v2_version=version, v1=0, v23_sep=None, padding=lambda _: 0)
        result.extend(frames(stream.getvalue()))
    return b"".join(result)


def update(original: PrefixTags, edit: TagEdit) -> bytes:
    if edit.empty:
        return original.prefix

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

    version = original.prefix[3] if original.prefix else 4
    items = frames(original.prefix)
    names = {field.name for field in edit.fields}
    if any(value == "" for field in edit.fields for value in field.values):
        raise ValueError(
            "MP3 text values cannot be empty. Choose Remove field instead."
        )
    kept = [
        raw
        for raw in items
        if name_for(raw, version) not in names
        and not (edit.pictures is not None and raw[:4] == b"APIC")
    ]
    document = ID3()
    old_comments = [
        frame
        for raw in items
        if raw[:4] == b"COMM"
        for frame in decode(raw, version).values()
    ]
    for field in edit.fields:
        if not field.values:
            continue
        if field.name == "COMMENT":
            position = 0
            for comment in old_comments:
                count = len(comment.text)
                values = field.values[position : position + count]
                position += count
                if values:
                    comment.text = list(values)
                    document.add(comment)

            for index, value in enumerate(field.values[position:], start=position):
                desc = f"OAC comment {index + 1}"
                while any(c.desc == desc for c in old_comments):
                    desc += "_"
                comment = COMM(encoding=3, lang="eng", desc=desc, text=[value])
                document.add(comment)
        elif field.name in TEXT_FRAMES:
            identifier = TEXT_FRAMES[field.name]
            if version == 3 and field.name == "DATE":
                if any(
                    len(v) != 4 or not v.isascii() or not v.isdecimal()
                    for v in field.values
                ):
                    raise ValueError("ID3v2.3 dates must be four-digit years")
                identifier = "TYER"
            document.add(Frames[identifier](encoding=3, text=list(field.values)))
        else:
            document.add(TXXX(encoding=3, desc=field.name, text=list(field.values)))
    if edit.pictures is not None:
        descriptions = [p.description for p in edit.pictures]
        if len(set(descriptions)) != len(descriptions):
            raise ValueError(
                "MP3 artwork needs a different description for each picture"
            )
        for picture in edit.pictures:
            info = inspect_image(picture.data)
            document.add(
                APIC(
                    encoding=3,
                    mime=info.media_type,
                    type=picture.role,
                    desc=picture.description,
                    data=picture.data,
                )
            )

    changed = encode(document, version)
    new_audio_start = 10 + sum(map(len, kept)) + len(changed)
    if new_audio_start > MAX_METADATA_BYTES:
        raise ValueError("ID3 metadata exceeds 32 MiB")
    data = (
        b"".join(
            relocate_audio_positions(
                raw,
                version,
                old_audio_start=original.audio_start,
                new_audio_start=new_audio_start,
            )
            for raw in kept
        )
        + changed
    )
    return header(version, len(data)) + data
