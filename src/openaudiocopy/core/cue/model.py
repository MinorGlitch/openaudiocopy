"""Parsed CUE input with native tags, text projections and file-local addresses.

Tags retain every supported declared field, including explicit empty values.
The title, performer and composer strings are display/naming projections.
"""

from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.models.output import AlbumMetadata, CueIndex


class SplitMode(StrEnum):
    WITH_GAPS = "With Gaps"
    CORRECTED = "With Gaps Corrected"
    WITHOUT_GAPS = "Leave Out Gaps"
    INDICES = "Individual Indices"


@dataclass(frozen=True, slots=True)
class Track:
    number: int
    indices: tuple[CueIndex, ...]
    title: str = ""
    performer: str = ""
    composer: str = ""
    pregap: int = 0
    postgap: int = 0
    flags: tuple[str, ...] = ()
    tags: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class CueDocument:
    files: tuple[str, ...]
    tracks: tuple[Track, ...]
    album: AlbumMetadata = AlbumMetadata()
    tags: tuple[tuple[str, str], ...] = ()
    warnings: tuple[str, ...] = ()
    cdtext_file: str | None = None
