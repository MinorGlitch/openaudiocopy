"""How MP3 files are tagged, and the comment extraction writes, as in EAC.

These are Compression Options' ID3 Tag and Comment pages. The ID3 settings
apply to every MP3 file OpenAudioCopy tags; the comment applies to every
extracted file's comment, in any format.
"""

from dataclasses import dataclass
from enum import StrEnum

MAX_PADDING_KB = 1024


class Id3Version(StrEnum):
    """The ID3v2 version written at the start of the file."""

    V2_2 = "2.2"
    V2_3 = "2.3"
    V2_4 = "2.4"


class Id3v1(StrEnum):
    """The 128-byte ID3v1 tag at the end of the file."""

    NONE = "none"
    V1_0 = "1.0"
    # V1.1 keeps the track number in the last two bytes of the comment.
    V1_1 = "1.1"


class Id3Text(StrEnum):
    """How ID3v2 text fields are encoded."""

    # Latin-1 when a field fits, otherwise UTF-16: nothing is lost.
    LATIN1_OR_UTF16 = "latin-1 or utf-16"
    UTF16 = "utf-16"
    # ID3v2.4 only; other versions use UTF-16 for fields Latin-1 cannot hold.
    UTF8 = "utf-8"


@dataclass(frozen=True, slots=True)
class Id3Settings:
    # None writes no ID3v2 tag.
    version: Id3Version | None = Id3Version.V2_3
    v1: Id3v1 = Id3v1.NONE
    # Room left after the frames for later edits.
    padding_kb: int = 0
    text: Id3Text = Id3Text.UTF16
    # "Use track format xx/xx": the track number with the number of tracks.
    track_total: bool = True
    unsynchronisation: bool = False
    # "Add cover image to ID3V2 tag", together with a preset's own box.
    cover: bool = True
    # Repeated values (two artists) in ID3v2.2/v2.3, which have no standard
    # for them: kept apart by a null, or joined with /. ID3v2.4 keeps them
    # apart.
    separate_values: bool = True

    def __post_init__(self) -> None:
        if self.version is not None and not isinstance(self.version, Id3Version):
            raise ValueError("Unknown ID3v2 version")
        if not isinstance(self.v1, Id3v1) or not isinstance(self.text, Id3Text):
            raise ValueError("Unknown ID3 choice")
        if any(
            type(value) is not bool
            for value in (
                self.track_total,
                self.unsynchronisation,
                self.cover,
                self.separate_values,
            )
        ):
            raise ValueError("ID3 switches must be boolean")
        if type(self.padding_kb) is not int or not (
            0 <= self.padding_kb <= MAX_PADDING_KB
        ):
            raise ValueError(f"ID3 padding must be 0 to {MAX_PADDING_KB} kB")


DEFAULT_ID3 = Id3Settings()


class CommentMode(StrEnum):
    """EAC's "Construction of the ID3 Tag comment field on extraction"."""

    CD_COMMENT = "cd comment"
    TRACK = "track number"
    CRC = "crc"
    DISC_ID = "freedb id"
    TEXT = "text"


@dataclass(frozen=True, slots=True)
class CommentSettings:
    mode: CommentMode = CommentMode.CD_COMMENT
    text: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.mode, CommentMode):
            raise ValueError("Unknown comment choice")
        if not isinstance(self.text, str) or len(self.text) > 1024:
            raise ValueError("The comment text is too long")


DEFAULT_COMMENT = CommentSettings()


def comment_text(
    settings: CommentSettings,
    *,
    cd_comment: str,
    track_number: int | None,
    disc_id: int | None,
    crc: str | None,
) -> str:
    """The comment EAC writes for one file; empty when there is none."""
    if settings.mode == CommentMode.TRACK and track_number is not None:
        return f"Track {track_number}"
    if settings.mode == CommentMode.CRC:
        return f"CRC : {crc.upper()}" if crc else ""
    if settings.mode == CommentMode.DISC_ID:
        return f"freedbID : {disc_id:08X}" if disc_id else ""
    if settings.mode == CommentMode.TEXT:
        return settings.text
    return cd_comment
