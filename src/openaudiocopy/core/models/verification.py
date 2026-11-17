"""Database checksum matches for the available audio, separate from file integrity."""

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
class PressingMatch:
    """A complete v1 checksum window matched at a comparison offset."""

    offset_frames: int
    checksum: int
    confidence: int


@dataclass(frozen=True, slots=True)
class PressingSearch:
    radius: int
    checked_offsets: int
    matches: tuple[PressingMatch, ...] = ()

    @property
    def complete(self) -> bool:
        return self.checked_offsets == 2 * self.radius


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
    pressings: PressingSearch | None = None

    @property
    def display_status(self) -> str:
        if self.status != VerificationStatus.VERIFIED and self.pressing_verified:
            return "Verified at offset"
        return self.status.value

    @property
    def pressing_verified(self) -> bool:
        return self.pressings is not None and any(
            match.confidence > 0 for match in self.pressings.matches
        )


NOT_VERIFIED = VerificationResult()
