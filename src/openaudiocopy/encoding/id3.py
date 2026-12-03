"""MP3 tags: native metadata written as the ID3 Tag page chooses, then checked.

The tag bytes come from the core ID3 writer, in any ID3v2 version with or
without ID3v1. Mutagen reads them back, so every value is checked as a player
would read it.
"""

import shutil
from collections import Counter
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from typing import Protocol, cast

from mutagen._constants import GENRES
from mutagen.id3 import APIC, COMM, ID3, TXXX, USLT, ID3NoHeaderError

from openaudiocopy.audiofiles.id3_fields import FRAME_FIELDS, TEXT_FRAMES
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags
from openaudiocopy.core.models.id3 import Id3Settings, Id3Version
from openaudiocopy.core.tagging.id3 import (
    BinaryFrame,
    CommentFrame,
    Frame,
    LyricsFrame,
    PictureFrame,
    TextFrame,
    UserTextFrame,
    id3v1_tag,
    id3v2_tag,
)
from openaudiocopy.images import inspect_image

from .input import EncoderMetadata, PreparedArtwork
from .process import EncoderError


class _TextFrame(Protocol):
    text: list[object]
    desc: str
    lang: str


class _LyricsFrame(Protocol):
    text: str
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


# Frames OpenAudioCopy adds about the file itself, not the music.
TECHNICAL_FRAMES = frozenset({"TLEN", "MCDI", "TENC", "TSSE"})


class _Picture(Protocol):
    @property
    def data(self) -> bytes: ...

    @property
    def role(self) -> int: ...

    @property
    def description(self) -> str: ...


def native_frames(
    tags: tuple[tuple[str, str], ...],
    pictures: Sequence[_Picture],
    settings: Id3Settings,
    *,
    length_ms: int | None = None,
    disc_toc: bytes = b"",
    encoder_credit: str = "",
) -> list[Frame]:
    """Native fields, artwork and EAC's file frames as ID3 frames.

    Encoding and Edit Tags both write their frames through this mapping.
    """
    fields: dict[str, list[str]] = {}
    for key, value in tags:
        fields.setdefault(key, []).append(value)

    frames: list[Frame] = []
    track = fields.pop("TRACKNUMBER", [])
    tracks = fields.pop("TRACKTOTAL", [])
    if track and tracks and settings.track_total:
        frames.append(TextFrame("TRCK", (f"{track[0]}/{tracks[0]}",)))
    else:
        if track:
            frames.append(TextFrame("TRCK", tuple(track)))
        if tracks:
            frames.append(UserTextFrame("TRACKTOTAL", tuple(tracks)))
    disc = fields.pop("DISCNUMBER", [])
    discs = fields.pop("DISCTOTAL", [])
    if disc and discs:
        frames.append(TextFrame("TPOS", (f"{disc[0]}/{discs[0]}",)))
    else:
        if disc:
            frames.append(TextFrame("TPOS", tuple(disc)))
        if discs:
            frames.append(UserTextFrame("DISCTOTAL", tuple(discs)))

    for key, values in fields.items():
        if key in TEXT_FRAMES:
            frames.append(TextFrame(TEXT_FRAMES[key], tuple(values)))
        elif key == "COMMENT":
            for index, value in enumerate(values):
                description = "" if index == 0 else f"Comment {index + 1:04d}"
                frames.append(CommentFrame(value, description))
        elif key == "LYRICS":
            for index, value in enumerate(values):
                description = "" if index == 0 else f"Lyrics {index + 1:04d}"
                frames.append(LyricsFrame(value, description))
        else:
            frames.append(UserTextFrame(key, tuple(values)))

    seen = set()
    for picture in pictures if settings.cover else ():
        if picture.description in seen:
            raise EncoderError(
                "ID3 artwork needs a unique description for each picture"
            )
        seen.add(picture.description)
        frames.append(
            PictureFrame(
                picture.data,
                inspect_image(picture.data).media_type,
                picture.role,
                picture.description,
            )
        )

    if length_ms is not None:
        frames.append(TextFrame("TLEN", (str(length_ms),)))
    if disc_toc:
        frames.append(BinaryFrame("MCDI", disc_toc))
    if encoder_credit:
        frames.append(TextFrame("TENC", (encoder_credit,)))
    return frames


def _tag(metadata: EncoderMetadata, length_ms: int | None) -> bytes:
    settings = metadata.id3
    if settings.version is None:
        return b""
    try:
        return id3v2_tag(
            native_frames(
                metadata.values,
                metadata.pictures,
                settings,
                length_ms=length_ms,
                disc_toc=metadata.disc_toc,
                encoder_credit=metadata.encoder_credit,
            ),
            settings.version,
            text=settings.text,
            padding=settings.padding_kb * 1024,
            unsynchronisation=settings.unsynchronisation,
            separate_values=settings.separate_values,
        )
    except ValueError as error:
        raise EncoderError(str(error)) from error


def _v1(metadata: EncoderMetadata) -> bytes:
    values = grouped_tags(metadata.values)

    def first(key: str) -> str:
        return values.get(key, ("",))[0]

    track = first("TRACKNUMBER")
    genre = first("GENRE").casefold()
    index = next(
        (number for number, name in enumerate(GENRES) if name.casefold() == genre),
        None,
    )
    return id3v1_tag(
        metadata.id3.v1,
        title=first("TITLE"),
        artist=first("ARTIST"),
        album=first("ALBUM"),
        year=first("DATE"),
        comment=first("COMMENT"),
        track=int(track) if track.isdigit() else None,
        genre=index,
    )


def id3_values(
    values: tuple[tuple[str, str], ...],
    version: Id3Version | None,
    *,
    separate: bool = True,
) -> dict[str, tuple[str, ...]]:
    """The values a reader finds in a tag of this version.

    In ID3v2.2 and v2.3 a date is a year or a full date, and repeated values
    are joined with / unless they are kept apart.
    """
    expected = grouped_tags(values)
    if version != Id3Version.V2_4:
        joined: dict[str, tuple[str, ...]] = {}
        for key, field in expected.items():
            if key == "DATE":
                date = field[0]
                if not date[:4].isdigit():
                    continue
                full = len(date) >= 10 and date[5:7].isdigit() and date[8:10].isdigit()
                joined[key] = (date[:10] if full else date[:4],)
            elif key == "COMMENT" or len(field) == 1 or separate:
                joined[key] = field
            else:
                joined[key] = ("/".join(field),)
        expected = joined
    return expected


def _check(
    metadata: EncoderMetadata,
    values: tuple[tuple[str, str], ...],
    pictures: tuple[tuple[bytes, int, str], ...],
) -> None:
    wanted = (
        tuple((p.data, p.role, p.description) for p in metadata.pictures)
        if metadata.id3.cover
        else ()
    )
    expected = id3_values(
        metadata.values,
        metadata.id3.version,
        separate=metadata.id3.separate_values,
    )
    if grouped_tags(values) != expected or Counter(pictures) != Counter(wanted):
        raise EncoderError(
            "ID3 cannot preserve these metadata values without changing them"
        )


def _read(document: ID3) -> tuple[EncoderMetadata, tuple[str, ...]]:
    tags = []
    pictures = []
    unsupported = []
    comments = []
    lyrics: list[_LyricsFrame] = []
    for frame in document.values():
        key = FRAME_FIELDS.get(frame.FrameID)
        if frame.FrameID in TECHNICAL_FRAMES:
            continue
        if frame.FrameID in ("TRCK", "TPOS") and len(frame.text) == 1:
            # "Use track format xx/xx": the number and the total.
            number, _, total = str(frame.text[0]).partition("/")
            tags.append((key or "", number))
            if total:
                tags.append(
                    ("TRACKTOTAL" if frame.FrameID == "TRCK" else "DISCTOTAL", total)
                )
        elif key is not None:
            tags.extend((key, str(value)) for value in frame.text)
        elif isinstance(frame, TXXX):
            text = cast(_TextFrame, frame)
            name = str(text.desc)
            if name and name.isprintable() and len(name.encode("utf-8")) <= 65536:
                tags.extend((name, str(value)) for value in text.text)
            else:
                # An unnamed custom frame is no field; Edit Tags keeps it as is.
                unsupported.append("TXXX")
        elif isinstance(frame, COMM):
            comments.append(cast(_TextFrame, frame))
        elif isinstance(frame, USLT):
            lyrics.append(cast(_LyricsFrame, frame))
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
    for frame in sorted(lyrics, key=lambda f: f.desc):
        tags.append(("LYRICS", str(frame.text)))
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
    generated_lyrics = {f"Lyrics {index:04d}" for index in range(2, 257)}
    if any(
        f.lang != "eng" or (f.desc and f.desc not in generated_lyrics) for f in lyrics
    ):
        warnings.append("Lyrics language and description fields will not be copied.")
    return EncoderMetadata(tuple(tags), tuple(pictures)), tuple(warnings)


def validate_metadata(metadata: EncoderMetadata) -> None:
    """Build the tag and read it back before any audio is encoded."""
    tag = _tag(metadata, None)
    if len(tag) > 32 * 1024 * 1024:
        raise EncoderError("ID3 metadata exceeds the size limit")
    if tag:
        actual, _ = _read(ID3(BytesIO(tag)))
        _check(
            metadata,
            actual.values,
            tuple((p.data, p.role, p.description) for p in actual.pictures),
        )


def write_metadata(
    path: Path, metadata: EncoderMetadata, *, frames: int | None = None
) -> None:
    """Put the ID3v2 tag before the audio and the ID3v1 tag after it."""
    validate_metadata(metadata)
    length_ms = frames * 1000 // 44100 if frames is not None else None
    prefix = _tag(metadata, length_ms)
    suffix = _v1(metadata)
    if not prefix and not suffix:
        return
    tagged = path.with_name(path.name + ".tagged")
    with path.open("rb") as audio, tagged.open("xb") as output:
        output.write(prefix)
        shutil.copyfileobj(audio, output, 1024 * 1024)
        output.write(suffix)
    tagged.replace(path)


def verify_metadata(path: Path, metadata: EncoderMetadata) -> None:
    """Check the written tags as a reader finds them."""
    if metadata.id3.version is not None:
        actual, warnings = read_metadata(path)
        if warnings:
            raise EncoderError("MP3 metadata differs from the encoding plan")
        _check(
            metadata,
            actual.values,
            tuple((p.data, p.role, p.description) for p in actual.pictures),
        )
    suffix = _v1(metadata)
    if suffix:
        with path.open("rb") as stream:
            stream.seek(-128, 2)
            if stream.read(128) != suffix:
                raise EncoderError("The ID3v1 tag differs from the encoding plan")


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
