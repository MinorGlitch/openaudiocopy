"""ID3 tags in every major version, written from plain frame values.

ID3v2.2, v2.3 and v2.4 tags and the 128-byte ID3v1.0 and v1.1 tags are
built here as bytes, independently of files and libraries. Frames are given
by their ID3v2.3/v2.4 names; v2.2's three-letter names, its picture format
and the date frames of each version are chosen when the tag is written.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.id3 import Id3Text, Id3v1, Id3Version

MAX_TAG_BYTES = (1 << 28) - 1


@dataclass(frozen=True, slots=True)
class TextFrame:
    """A text frame such as TIT2, with one or more values."""

    frame_id: str
    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class UserTextFrame:
    """TXXX: a named text value without a standard frame."""

    description: str
    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CommentFrame:
    text: str
    description: str = ""
    language: str = "eng"


@dataclass(frozen=True, slots=True)
class LyricsFrame:
    """Unsynchronised lyrics (USLT), laid out like a comment."""

    text: str
    description: str = ""
    language: str = "eng"


@dataclass(frozen=True, slots=True)
class PictureFrame:
    data: bytes
    mime: str
    role: int = 3
    description: str = ""


@dataclass(frozen=True, slots=True)
class RawFrame:
    """A frame kept from an existing tag, header included, written unchanged.

    It must already be in the format of the tag being written.
    """

    data: bytes


@dataclass(frozen=True, slots=True)
class BinaryFrame:
    """A frame of raw bytes, such as MCDI, the CD's table of contents."""

    frame_id: str
    data: bytes


type Frame = (
    TextFrame
    | UserTextFrame
    | CommentFrame
    | LyricsFrame
    | PictureFrame
    | BinaryFrame
    | RawFrame
)

# ID3v2.2's names for the frames OpenAudioCopy writes.
V2_2_NAMES = {
    "TIT1": "TT1",
    "TIT2": "TT2",
    "TIT3": "TT3",
    "TPE1": "TP1",
    "TPE2": "TP2",
    "TPE3": "TP3",
    "TPE4": "TP4",
    "TALB": "TAL",
    "TCOM": "TCM",
    "TCON": "TCO",
    "TCOP": "TCR",
    "TBPM": "TBP",
    "TRCK": "TRK",
    "TPOS": "TPA",
    "TSRC": "TRC",
    "TEXT": "TXT",
    "TLAN": "TLA",
    "TLEN": "TLE",
    "TENC": "TEN",
    "TSSE": "TSS",
    "TPUB": "TPB",
    "TYER": "TYE",
    "TDAT": "TDA",
    "TXXX": "TXX",
    "COMM": "COM",
    "USLT": "ULT",
    "APIC": "PIC",
    "MCDI": "MCI",
}
V2_2_PICTURE_FORMATS = {
    "image/jpeg": b"JPG",
    "image/png": b"PNG",
    "image/gif": b"GIF",
    "image/bmp": b"BMP",
}
LATIN1, UTF16, UTF8 = 0, 1, 3


def _encoding(texts: Sequence[str], policy: Id3Text, version: Id3Version) -> int:
    if policy == Id3Text.UTF16:
        return UTF16
    if policy == Id3Text.UTF8 and version == Id3Version.V2_4:
        return UTF8
    try:
        for text in texts:
            text.encode("latin-1")
    except UnicodeEncodeError:
        return UTF16
    return LATIN1


def _encode(text: str, encoding: int) -> bytes:
    if encoding == LATIN1:
        return text.encode("latin-1")
    if encoding == UTF8:
        return text.encode("utf-8")
    return b"\xff\xfe" + text.encode("utf-16-le")


def _terminator(encoding: int) -> bytes:
    return b"\0\0" if encoding == UTF16 else b"\0"


def _text(
    values: Sequence[str], encoding: int, version: Id3Version, separate: bool
) -> bytes:
    """Values of one frame, kept apart by a null or joined with /.

    ID3v2.4 keeps them apart. Older versions have no standard for repeated
    values: a null keeps them apart for readers that know it, and others
    show the first; / joins them into one text every reader shows.
    """
    if version == Id3Version.V2_4 or separate:
        return _terminator(encoding).join(_encode(v, encoding) for v in values)
    return _encode("/".join(values), encoding)


def _dates(frame: TextFrame, version: Id3Version) -> list[TextFrame]:
    """TDRC for v2.4; the year and DDMM date frames for older versions."""
    if version == Id3Version.V2_4:
        return [frame]
    value = frame.values[0] if frame.values else ""
    result = [TextFrame("TYER", (value[:4],))] if value[:4].isdigit() else []
    if len(value) >= 10 and value[5:7].isdigit() and value[8:10].isdigit():
        result.append(TextFrame("TDAT", (value[8:10] + value[5:7],)))
    return result


def _payload(
    frame: TextFrame
    | UserTextFrame
    | CommentFrame
    | LyricsFrame
    | PictureFrame
    | BinaryFrame,
    policy: Id3Text,
    version: Id3Version,
    separate: bool,
) -> tuple[str, bytes]:
    if isinstance(frame, TextFrame):
        encoding = _encoding(frame.values, policy, version)
        return frame.frame_id, bytes([encoding]) + _text(
            frame.values, encoding, version, separate
        )
    if isinstance(frame, UserTextFrame):
        encoding = _encoding((frame.description, *frame.values), policy, version)
        return "TXXX", (
            bytes([encoding])
            + _encode(frame.description, encoding)
            + _terminator(encoding)
            + _text(frame.values, encoding, version, separate)
        )
    if isinstance(frame, CommentFrame | LyricsFrame):
        encoding = _encoding((frame.description, frame.text), policy, version)
        language = frame.language.encode("latin-1")[:3].ljust(3, b" ")
        return "COMM" if isinstance(frame, CommentFrame) else "USLT", (
            bytes([encoding])
            + language
            + _encode(frame.description, encoding)
            + _terminator(encoding)
            + _encode(frame.text, encoding)
        )
    if isinstance(frame, PictureFrame):
        encoding = _encoding((frame.description,), policy, version)
        if version == Id3Version.V2_2:
            image = V2_2_PICTURE_FORMATS.get(frame.mime)
            if image is None:
                raise ValueError(f"ID3v2.2 cannot hold a {frame.mime} picture")
        else:
            image = frame.mime.encode("latin-1") + b"\0"
        return "APIC", (
            bytes([encoding])
            + image
            + bytes([frame.role])
            + _encode(frame.description, encoding)
            + _terminator(encoding)
            + frame.data
        )
    return frame.frame_id, frame.data


def unsynchronise(data: bytes) -> bytes:
    """Break every false MPEG sync: a zero after each 0xFF that needs one."""
    result = bytearray()
    for index, byte in enumerate(data):
        result.append(byte)
        if byte == 0xFF:
            following = data[index + 1] if index + 1 < len(data) else None
            if following is None or following >= 0xE0 or following == 0:
                result.append(0)
    return bytes(result)


def syncsafe(value: int) -> bytes:
    return bytes((value >> shift) & 0x7F for shift in (21, 14, 7, 0))


def id3v2_tag(
    frames: Sequence[Frame],
    version: Id3Version,
    *,
    text: Id3Text = Id3Text.UTF16,
    padding: int = 0,
    unsynchronisation: bool = False,
    separate_values: bool = True,
) -> bytes:
    """A complete ID3v2 tag of the chosen version, with its header."""
    expanded: list[Frame] = []
    for frame in frames:
        if isinstance(frame, TextFrame) and frame.frame_id == "TDRC":
            expanded.extend(_dates(frame, version))
        else:
            expanded.append(frame)

    body = bytearray()
    for frame in expanded:
        if isinstance(frame, RawFrame):
            body += frame.data
            continue
        frame_id, data = _payload(frame, text, version, separate_values)
        if version == Id3Version.V2_2:
            name = V2_2_NAMES.get(frame_id)
            if name is None:
                raise ValueError(f"ID3v2.2 has no frame for {frame_id}")
            body += name.encode("ascii") + len(data).to_bytes(3, "big") + data
        elif version == Id3Version.V2_3:
            body += frame_id.encode("ascii") + len(data).to_bytes(4, "big") + b"\0\0"
            body += data
        else:
            flags = b"\0\0"
            if unsynchronisation:
                unsynced = unsynchronise(data)
                if unsynced != data:
                    data, flags = unsynced, b"\0\x02"
            body += frame_id.encode("ascii") + syncsafe(len(data)) + flags + data

    flags = 0
    if unsynchronisation:
        flags = 0x80
        if version != Id3Version.V2_4:
            body = bytearray(unsynchronise(bytes(body)))
    body += bytes(padding)
    if len(body) > MAX_TAG_BYTES:
        raise ValueError("The ID3 tag is too large")
    return tag_header(version, len(body), flags) + bytes(body)


MAJOR = {Id3Version.V2_2: 2, Id3Version.V2_3: 3, Id3Version.V2_4: 4}


def tag_header(version: Id3Version, size: int, flags: int = 0) -> bytes:
    """The ten-byte ID3v2 header for a tag body of `size` bytes."""
    return b"ID3" + bytes((MAJOR[version], 0, flags)) + syncsafe(size)


@dataclass(frozen=True, slots=True)
class ParsedTag:
    version: Id3Version
    # Each frame with its header, as the tag's version writes it.
    frames: tuple[bytes, ...]


def _resynchronise(data: bytes) -> bytes:
    return data.replace(b"\xff\x00", b"\xff")


def parse_tag(tag: bytes) -> ParsedTag:
    """Split an ID3v2 tag into its frames, undoing tag-wide unsynchronisation."""
    if len(tag) < 10 or tag[:3] != b"ID3" or tag[3] not in (2, 3, 4):
        raise ValueError("Unsupported ID3v2 tag")
    version = {2: Id3Version.V2_2, 3: Id3Version.V2_3, 4: Id3Version.V2_4}[tag[3]]
    flags = tag[5]
    if flags & 0x40:
        raise ValueError(
            "ID3 tags with an extended header or compression cannot be edited"
        )
    if any(byte & 0x80 for byte in tag[6:10]):
        raise ValueError("Invalid ID3 tag size")
    size = sum(b << shift for b, shift in zip(tag[6:10], (21, 14, 7, 0), strict=True))
    body = tag[10 : 10 + size]
    if len(body) != size:
        raise ValueError("Truncated ID3 tag")
    if flags & 0x80 and version != Id3Version.V2_4:
        body = _resynchronise(body)

    header = 6 if version == Id3Version.V2_2 else 10
    name_length = 3 if version == Id3Version.V2_2 else 4
    frames = []
    position = 0
    while position + header <= len(body) and body[position] != 0:
        raw = body[position : position + header]
        if any(not (48 <= c <= 57 or 65 <= c <= 90) for c in raw[:name_length]):
            raise ValueError("Invalid ID3 frame header")
        if version == Id3Version.V2_2:
            length = int.from_bytes(raw[3:6], "big")
        elif version == Id3Version.V2_3:
            length = int.from_bytes(raw[4:8], "big")
        else:
            if any(c & 0x80 for c in raw[4:8]):
                raise ValueError("Invalid ID3 frame size")
            length = sum(
                c << shift for c, shift in zip(raw[4:8], (21, 14, 7, 0), strict=True)
            )
        end = position + header + length
        if end > len(body):
            raise ValueError("Truncated ID3 frame")
        frames.append(body[position:end])
        position = end
    if any(body[position:]):
        raise ValueError("Invalid ID3 padding")
    return ParsedTag(version, tuple(frames))


def _v1_field(text: str, size: int) -> bytes:
    """Latin-1, as ID3v1 holds; an overlong value ends with "..", as in EAC."""
    data = text.encode("latin-1", errors="replace")
    if len(data) > size:
        data = data[: size - 2] + b".."
    return data.ljust(size, b"\0")


def id3v1_tag(
    version: Id3v1,
    *,
    title: str = "",
    artist: str = "",
    album: str = "",
    year: str = "",
    comment: str = "",
    track: int | None = None,
    genre: int | None = None,
) -> bytes:
    """The 128-byte tag at the end of a file; V1.1 adds the track number."""
    if version == Id3v1.NONE:
        return b""
    comment_field = _v1_field(comment, 30)
    if version == Id3v1.V1_1 and track is not None and 0 < track < 256:
        comment_field = _v1_field(comment, 28) + bytes((0, track))
    year_field = year[:4] if len(year) >= 4 and year[:4].isdigit() else "    "
    genre_byte = genre if genre is not None and 0 <= genre < 255 else 255
    return (
        b"TAG"
        + _v1_field(title, 30)
        + _v1_field(artist, 30)
        + _v1_field(album, 30)
        + year_field.encode("ascii")
        + comment_field
        + bytes((genre_byte,))
    )


def table_of_contents(layout: DiscLayout) -> bytes:
    """The CD's TOC as a drive returns it (READ TOC format 0), for MCDI.

    Two bytes of length, the first and last track numbers, then eight bytes
    for each track and the lead-out: control flags, track number and LBA.
    """
    descriptors = bytearray()
    for track in layout.tracks:
        control = 0
        if track.kind == TrackKind.DATA:
            control |= 0x04
        if track.copy_permitted:
            control |= 0x02
        if track.emphasis is not None and track.emphasis.toc:
            control |= 0x01
        descriptors += bytes((0, 0x10 | control, track.number, 0))
        descriptors += int(track.start).to_bytes(4, "big", signed=True)
    descriptors += bytes((0, 0x10, 0xAA, 0)) + int(layout.lead_out).to_bytes(
        4, "big", signed=True
    )
    body = bytes((layout.tracks[0].number, layout.tracks[-1].number)) + descriptors
    return len(body).to_bytes(2, "big") + body


def encoder_credit(*, eac: bool) -> str:
    """TENC: OpenAudioCopy and its version; EAC's own text for EAC logs."""
    if eac:
        return "Exact Audio Copy   (V1.8 from 15. July 2024)"
    from importlib.metadata import PackageNotFoundError

    from openaudiocopy.core.release import installed_version

    try:
        return f"OpenAudioCopy ({installed_version()})"
    except PackageNotFoundError:
        return "OpenAudioCopy"
