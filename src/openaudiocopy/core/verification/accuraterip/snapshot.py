"""Immutable verification input, with no knowledge of HTTP or cache storage."""

from dataclasses import dataclass

from openaudiocopy.core.verification.lookup import LookupStatus

from .disc import AccurateRipDiscId
from .records import AccurateRipDatabase


@dataclass(frozen=True, slots=True)
class AccurateRipSnapshot:
    disc: AccurateRipDiscId | None
    status: LookupStatus
    detail: str
    database: AccurateRipDatabase | None = None

    def __post_init__(self) -> None:
        if (self.status == LookupStatus.AVAILABLE) != (self.database is not None):
            raise ValueError("Available lookup requires a database snapshot")
        if self.database is not None and self.database.disc != self.disc:
            raise ValueError("Database and lookup disc identities differ")
