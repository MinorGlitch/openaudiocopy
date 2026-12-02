"""Immutable mappings from addressed audio to files and CUE index locations."""

import re
from dataclasses import dataclass
from enum import StrEnum

from .processing import PcmProcessing
from .units import FRAMES_PER_SECTOR, SampleFrameCount, SampleFramePosition, SampleRange


def validate_cue_time(sectors: int) -> None:
    if type(sectors) is not int or not 0 <= sectors < 100 * 60 * 75:
        raise ValueError("CUE time is outside 00:00:00–99:59:74")


class OutputMode(StrEnum):
    TRACKS = "tracks"
    IMAGE = "image"
    RANGE = "range"
    INDICES = "indices"
    CATALOG = "catalog"


@dataclass(frozen=True, slots=True)
class CueMetadataSettings:
    include_text: bool = True
    read_codes: bool = False

    def __post_init__(self) -> None:
        if type(self.include_text) is not bool or type(self.read_codes) is not bool:
            raise ValueError("CUE metadata settings must be boolean")


DEFAULT_CUE_METADATA = CueMetadataSettings()


class CueEncoding(StrEnum):
    """How a CUE sheet's text is stored."""

    UTF8 = "utf-8"
    UTF8_BOM = "utf-8-bom"
    # The system's Windows ANSI code page, as EAC writes its sheets.
    ANSI = "ansi"


@dataclass(frozen=True, slots=True)
class AlbumMetadata:
    title: str = ""
    performer: str = ""


@dataclass(frozen=True, slots=True)
class OutputSpan:
    track_number: int
    source: SampleRange
    file_start: SampleFramePosition

    @property
    def file_range(self) -> SampleRange:
        return SampleRange(
            self.file_start, SampleFramePosition(self.file_start + self.source.frames)
        )


@dataclass(frozen=True, slots=True)
class AudioFile:
    filename: str
    session_number: int
    spans: tuple[OutputSpan, ...]
    index_number: int | None = None
    processing: PcmProcessing = PcmProcessing()

    @property
    def frames(self) -> SampleFrameCount:
        return SampleFrameCount(sum(span.source.frames for span in self.spans))


@dataclass(frozen=True, slots=True)
class CueIndex:
    number: int
    filename: str
    frame: SampleFramePosition

    def __post_init__(self) -> None:
        if self.frame % FRAMES_PER_SECTOR:
            raise ValueError("CUE indices must use whole-sector file positions")
        validate_cue_time(self.frame // FRAMES_PER_SECTOR)


@dataclass(frozen=True, slots=True)
class CueTrack:
    number: int
    title: str
    performer: str
    indices: tuple[CueIndex, ...]
    silence_pregap_sectors: int = 0
    flags: tuple[str, ...] = ()
    silence_postgap_sectors: int = 0
    # Repeated fields, including COMPOSER, have one representation for export.
    tags: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        validate_cue_time(self.silence_pregap_sectors)
        validate_cue_time(self.silence_postgap_sectors)


@dataclass(frozen=True, slots=True)
class CueSheet:
    filename: str
    session_number: int
    album: AlbumMetadata
    tracks: tuple[CueTrack, ...]
    warnings: tuple[str, ...] = ()
    noncompliant: bool = False
    tags: tuple[tuple[str, str], ...] = ()
    # REM DISCID: the CDDB disc ID in eight uppercase hexadecimal digits.
    disc_id: str = ""
    # REM COMMENT: the application that wrote the sheet. Without it, the
    # album's COMMENT tags are written instead.
    comment: str = ""
    # Write TITLE, PERFORMER and REM COMPOSER for the album and every track,
    # empty ones included, as EAC does with CD-Text in CUE sheets enabled.
    complete_text: bool = False
    encoding: CueEncoding = CueEncoding.UTF8

    def __post_init__(self) -> None:
        if self.disc_id and not re.fullmatch(r"[0-9A-F]{8}", self.disc_id):
            raise ValueError("A CUE disc ID has eight uppercase hexadecimal digits")
        if not isinstance(self.encoding, CueEncoding):
            raise ValueError("Unknown CUE text encoding")

    @property
    def audio_filenames(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                index.filename for track in self.tracks for index in track.indices
            )
        )


@dataclass(frozen=True, slots=True)
class OutputLayout:
    mode: OutputMode
    files: tuple[AudioFile, ...]
    cue_sheets: tuple[CueSheet, ...] = ()

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                message for cue in self.cue_sheets for message in cue.warnings
            )
        )

    def file_for(self, track_number: int) -> AudioFile:
        """Return a track's single file; split outputs must use files_for()."""
        files = self.files_for(track_number)
        if len(files) != 1:
            raise ValueError("Track does not map to exactly one output file")
        return files[0]

    def files_for(self, track_number: int) -> tuple[AudioFile, ...]:
        return tuple(
            file
            for file in self.files
            if any(span.track_number == track_number for span in file.spans)
        )
