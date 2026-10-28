"""Database evidence about covered audio, separate from file integrity."""

from dataclasses import dataclass
from enum import StrEnum


class VerificationStatus(StrEnum):
    NOT_RUN = "Not run"
    VERIFIED = "Verified"
    MISMATCH = "Mismatched"
    ABSENT = "Absent"
    INCOMPLETE = "Incomplete"
    UNAVAILABLE = "Unavailable"


@dataclass(frozen=True, slots=True)
class VerificationMatch:
    """Highest confidence reported by one matching record for this version.

    Counts are not summed across database blocks or checksum versions.
    """

    version: int
    checksum: int
    confidence: int


@dataclass(frozen=True, slots=True)
class VerificationChecksum:
    version: int
    checksum: int


@dataclass(frozen=True, slots=True)
class VerificationReference:
    """Confirmed checksum from the database, which does not identify its AR version."""

    checksum: int
    confidence: int


@dataclass(frozen=True, slots=True)
class VerificationResult:
    status: VerificationStatus = VerificationStatus.NOT_RUN
    detail: str = "No AccurateRip database snapshot supplied"
    matches: tuple[VerificationMatch, ...] = ()
    source_sha256: str | None = None
    disc_id: str | None = None
    calculated: tuple[VerificationChecksum, ...] = ()
    references: tuple[VerificationReference, ...] = ()
    coverage_complete: bool | None = None


NOT_VERIFIED = VerificationResult()
