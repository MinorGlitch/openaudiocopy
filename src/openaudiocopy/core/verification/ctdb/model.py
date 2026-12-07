"""CTDB disc and track checksums, and measured differences for each read pass."""

from dataclasses import dataclass, field
from typing import Literal

from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.verification.lookup import LookupStatus

from .disc import CTDBDisc


@dataclass(frozen=True, slots=True)
class CTDBEntry:
    identifier: int
    confidence: int
    crc32: int
    syndrome: tuple[int, ...]
    recovery_url: str | None = None
    recovery_symbols: int = 0
    track_crcs: tuple[int, ...] = ()
    # The entry's whole TOC as published. A submission confirms only an entry
    # whose TOC is the disc's own, data tracks and first track start included.
    toc: str = ""

    def __post_init__(self) -> None:
        for value, maximum in (
            (self.identifier, 2**63 - 1),
            (self.confidence, 2**31 - 1),
            (self.crc32, 0xFFFFFFFF),
        ):
            if type(value) is not int or not 0 <= value <= maximum:
                raise ValueError("Invalid CTDB entry value")
        if not isinstance(self.syndrome, tuple) or not 1 <= len(self.syndrome) <= 16:
            raise ValueError("Invalid CTDB syndrome size")
        if any(
            type(word) is not int or not 0 <= word <= 0xFFFF for word in self.syndrome
        ):
            raise ValueError("Invalid CTDB syndrome word")
        if (
            type(self.recovery_symbols) is not int
            or not 0 <= self.recovery_symbols <= 256
        ):
            raise ValueError("Invalid CTDB recovery symbol count")
        if self.recovery_url is not None and (
            not isinstance(self.recovery_url, str) or len(self.recovery_url) > 4096
        ):
            raise ValueError("Invalid CTDB recovery reference")
        if not isinstance(self.toc, str) or len(self.toc) > 1024:
            raise ValueError("Invalid CTDB entry TOC")
        if (
            not isinstance(self.track_crcs, tuple)
            or len(self.track_crcs) > 99
            or any(
                type(value) is not int or not 0 <= value <= 0xFFFFFFFF
                for value in self.track_crcs
            )
        ):
            raise ValueError("Invalid CTDB track checksums")


@dataclass(frozen=True, slots=True)
class CTDBDatabase:
    disc: CTDBDisc
    entries: tuple[CTDBEntry, ...]
    source_sha256: str


@dataclass(frozen=True, slots=True)
class CTDBSnapshot:
    disc: CTDBDisc
    status: LookupStatus
    detail: str
    database: CTDBDatabase | None = None

    def __post_init__(self) -> None:
        if (self.status == LookupStatus.AVAILABLE) != (self.database is not None):
            raise ValueError("Available CTDB lookup requires a database")
        if self.database is not None and self.database.disc != self.disc:
            raise ValueError("CTDB lookup and database identities differ")


@dataclass(frozen=True, slots=True)
class CTDBMatch:
    entry_id: int
    confidence: int
    # Positive means the matching window starts later in the corrected stream.
    # None means multiple offsets match; it must not be used to configure a drive.
    offset_frames: int | None
    crc32: int


@dataclass(frozen=True, slots=True)
class CTDBComparisonOffset:
    """Signature alignment only; it does not verify audio or configure a drive."""

    entry_id: int
    # Native sign: positive shifts the checksum window later in observed PCM.
    # None means equally supported offsets remain ambiguous.
    offset_frames: int | None
    signature_errors: int


@dataclass(frozen=True, slots=True)
class CTDBTrackMatch:
    entry_id: int
    confidence: int
    offset_frames: int | None
    basis: Literal["program", "track_crc", "recovery"]


@dataclass(frozen=True, slots=True)
class CTDBDifferenceRegion:
    """Track-relative channel-word bounds, with an exclusive end."""

    start_word: int
    end_word: int


@dataclass(frozen=True, slots=True)
class CTDBTrackDifference:
    entry_id: int
    confidence: int
    offset_frames: int
    # CUETools counts changed 16-bit channel samples, including both channels.
    affected_samples: int
    regions: tuple[CTDBDifferenceRegion, ...]
    recovery_sha256: str


@dataclass(frozen=True, slots=True)
class CTDBLocalization:
    entry_id: int
    status: Literal["localized", "unresolved", "unavailable", "limited"]
    detail: str = ""
    recovery_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class CTDBTrackResult:
    number: int
    status: VerificationStatus
    detail: str = ""
    matches: tuple[CTDBTrackMatch, ...] = ()
    differences: tuple[CTDBTrackDifference, ...] = ()

    @property
    def confidence(self) -> int:
        return sum(match.confidence for match in self.matches)


@dataclass(frozen=True, slots=True)
class CTDBResult:
    status: VerificationStatus
    detail: str
    disc_id: str | None = None
    source_sha256: str | None = None
    crc32: int | None = None
    matches: tuple[CTDBMatch, ...] = ()
    # Disc-relative range at zero comparison offset; each match shifts this range.
    checksum_window: SampleRange | None = None
    # A response hash identifies bytes, not whether the database contains a disc.
    database_entries: int | None = None
    total_confidence: int = 0
    tracks: tuple[CTDBTrackResult, ...] = ()
    localization: tuple[CTDBLocalization, ...] = ()
    comparison_offsets: tuple[CTDBComparisonOffset, ...] = ()


@dataclass(frozen=True, slots=True)
class CTDBPassResult(CTDBResult):
    kind: ReadPass = field(kw_only=True)
