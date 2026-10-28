"""Native ordered metadata mapped to standard ID3v2.4 frames through Mutagen."""

from collections import Counter
from io import BytesIO
from pathlib import Path
from typing import Protocol, cast

from mutagen.id3 import APIC, COMM, ID3, TXXX, Frames, ID3NoHeaderError

from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.images import inspect_image

from .input import EncoderMetadata, PreparedArtwork
from .process import EncoderError


class _TextFrame(Protocol):
    text: list[object]
    desc: str
    lang: str


class _PictureFrame(Protocol):
    data: bytes
    type: int
    desc: str


def grouped_tags(values: tuple[tuple[str, str], ...]) -> dict[str, tuple[str, ...]]:
    """ID3 orders frames independently; order within each repeated field is stable."""
    result: dict[str, tuple[str, ...]] = {}
    for key, value in values:
        result[key] = result.get(key, ()) + (value,)
    return result


_TEXT = {
    "TITLE": "TIT2",
    "ALBUM": "TALB",
    "ARTIST": "TPE1",
    "ALBUMARTIST": "TPE2",
    "COMPOSER": "TCOM",
    "GENRE": "TCON",
    "DATE": "TDRC",
    "TRACKNUMBER": "TRCK",
    "DISCNUMBER": "TPOS",
    "ISRC": "TSRC",
    "COPYRIGHT": "TCOP",
    "BPM": "TBPM",
    "CONDUCTOR": "TPE3",
    "LYRICIST": "TEXT",
    "LANGUAGE": "TLAN",
}
_KEYS = {value: key for key, value in _TEXT.items()}


def _document(metadata: EncoderMetadata) -> ID3:
    document = ID3()
    fields: dict[str, list[str]] = {}
    for key, value in metadata.values:
        fields.setdefault(key, []).append(value)
    for key, values in fields.items():
        if key in _TEXT:
            document.add(Frames[_TEXT[key]](encoding=3, text=values))
        elif key == "COMMENT":
            for index, value in enumerate(values):
                description = "" if index == 0 else f"Comment {index + 1:04d}"
                document.add(
                    COMM(encoding=3, lang="eng", desc=description, text=[value])
                )
        else:
            document.add(TXXX(encoding=3, desc=key, text=values))
    seen = set()
    for picture in metadata.pictures:
        if picture.description in seen:
            raise EncoderError(
                "ID3 artwork needs a unique description for each picture"
            )
        seen.add(picture.description)
        document.add(
            APIC(
                encoding=3,
                mime=picture.info.media_type,
                type=picture.role,
                desc=picture.description,
                data=picture.data,
            )
        )
    return document


def _read(document: ID3) -> tuple[EncoderMetadata, tuple[str, ...]]:
    tags = []
    pictures = []
    unsupported = []
    comments = []
    for frame in document.values():
        key = _KEYS.get(frame.FrameID)
        if key is not None:
            tags.extend((key, str(value)) for value in frame.text)
        elif isinstance(frame, TXXX):
            text = cast(_TextFrame, frame)
            tags.extend((text.desc, str(value)) for value in text.text)
        elif isinstance(frame, COMM):
            comments.append(cast(_TextFrame, frame))
        elif isinstance(frame, APIC):
            picture = cast(_PictureFrame, frame)
            pictures.append(
                PreparedArtwork(
                    picture.data,
                    inspect_image(picture.data),
                    int(picture.type),
                    picture.desc,
                )
            )
        else:
            unsupported.append(frame.FrameID)
    for frame in sorted(comments, key=lambda f: f.desc):
        tags.extend(("COMMENT", str(value)) for value in frame.text)
    warnings = []
    if unsupported or document.unknown_frames:
        warnings.append(
            "Unsupported ID3 frames will not be copied: "
            + ", ".join(sorted(set(unsupported)))
            + "."
        )
    generated_descriptions = {f"Comment {index:04d}" for index in range(2, 257)}
    if any(
        f.lang != "eng" or (f.desc and f.desc not in generated_descriptions)
        for f in comments
    ):
        warnings.append("Comment language and description fields will not be copied.")
    return EncoderMetadata(tuple(tags), tuple(pictures)), tuple(warnings)


def validate_metadata(metadata: EncoderMetadata) -> None:
    stream = BytesIO()
    _document(metadata).save(stream, v2_version=4, v1=0, padding=lambda _: 0)
    if len(stream.getbuffer()) > 32 * 1024 * 1024:
        raise EncoderError("ID3 metadata exceeds the size limit")
    stream.seek(0)
    actual, _ = _read(ID3(stream))
    if grouped_tags(actual.values) != grouped_tags(metadata.values) or Counter(
        actual.pictures
    ) != Counter(metadata.pictures):
        raise EncoderError(
            "ID3 cannot preserve these metadata values without changing them"
        )


def write_metadata(path: Path, metadata: EncoderMetadata) -> None:
    validate_metadata(metadata)
    _document(metadata).save(path, v2_version=4, v1=0, padding=lambda _: 0)


def read_metadata(path: Path) -> tuple[AudioTags, tuple[str, ...]]:
    from openaudiocopy.audiofiles.mp3 import id3_size

    with path.open("rb") as stream:
        size = id3_size(stream.read(10))
        if not size:
            # ID3v1 is bounded; Mutagen can translate its standard text fields.
            try:
                document = ID3(path)
            except ID3NoHeaderError:
                return AudioTags(), ()
        else:
            stream.seek(0)
            data = stream.read(size)
            if len(data) != size:
                raise ValueError("Truncated ID3 metadata")
            document = ID3(BytesIO(data))
    metadata, warnings = _read(document)
    return AudioTags(
        metadata.values,
        tuple(AudioPicture(p.data, p.role, p.description) for p in metadata.pictures),
    ), warnings
