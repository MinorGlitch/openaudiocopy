"""Saved audio locations and verification results, independent of extraction jobs."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.verification import VerificationResult
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.verification.accuraterip.snapshot import AccurateRipSnapshot
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.model import CTDBResult, CTDBSnapshot

Progress = Callable[[str, int, int], None]


@dataclass(frozen=True, slots=True)
class RipInput:
    paths: tuple[Path, ...]
    cue_encoding: str = "auto"
    tracks_confirmed: bool = False
    first_sector: int = 0

    def __post_init__(self) -> None:
        if not 1 <= len(self.paths) <= 99:
            raise ValueError("Choose one CUE sheet or up to 99 audio tracks")
        if type(self.tracks_confirmed) is not bool:
            raise ValueError("Track layout confirmation must be boolean")
        if type(self.first_sector) is not int or not 0 <= self.first_sector < 450000:
            raise ValueError("Invalid first track sector")

    @property
    def is_cue(self) -> bool:
        return len(self.paths) == 1 and self.paths[0].suffix.lower() == ".cue"


@dataclass(frozen=True, slots=True)
class RipFile:
    source: FileSource
    start: int
    sha256: str


@dataclass(frozen=True, slots=True)
class RipPlan:
    request: RipInput
    layout: DiscLayout
    files: tuple[RipFile, ...]
    cue_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class TrackVerification:
    number: int
    digest: PcmDigest
    accuraterip: VerificationResult


@dataclass(frozen=True, slots=True)
class RipResult:
    tracks: tuple[TrackVerification, ...]
    ctdb: CTDBResult


@dataclass(frozen=True, slots=True)
class RipCheck:
    plan: RipPlan
    result: RipResult
    accuraterip: AccurateRipSnapshot
    ctdb: CTDBSnapshot | None
    audio: CTDBAccumulator | None
