"""Native records cross the provider boundary; remote payloads stay in adapters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import Artwork, DiscRecord


@dataclass(frozen=True, slots=True)
class ReleaseLabel:
    name: str = ""
    catalogue_number: str = ""


@dataclass(frozen=True, slots=True)
class ReleaseDetails:
    """Edition information for choosing a result, independent of provider payloads."""

    date: str = ""
    country: str = ""
    labels: tuple[ReleaseLabel, ...] = ()
    format: str = ""


@dataclass(frozen=True, slots=True)
class ArtworkSource:
    provider: str
    identifier: str


@dataclass(frozen=True, slots=True)
class MetadataCandidate:
    record: DiscRecord
    source: str
    description: str
    release_id: str = ""
    medium: int = 1
    library_id: str | None = None
    details: ReleaseDetails = field(default_factory=ReleaseDetails)
    artwork_sources: tuple[ArtworkSource, ...] = ()
    covers: tuple[CoverChoice, ...] = ()
    requires_details: bool = False


@dataclass(frozen=True, slots=True)
class LookupResult:
    candidates: tuple[MetadataCandidate, ...]
    description: str


@dataclass(frozen=True, slots=True)
class CoverChoice:
    release_id: str
    identifier: str
    label: str
    role: str
    provider: str = "coverartarchive"
    # The archive's image types, such as Front, Back or Medium (the disc).
    types: tuple[str, ...] = ()


class MetadataProvider(Protocol):
    def lookup(
        self, layout: DiscLayout, cancel: CancellationToken, *, mode: FetchMode
    ) -> LookupResult: ...


@runtime_checkable
class MetadataDetailProvider(Protocol):
    def details(
        self,
        candidate: MetadataCandidate,
        cancel: CancellationToken,
        *,
        mode: FetchMode,
    ) -> MetadataCandidate: ...


@dataclass(frozen=True, slots=True)
class SubmissionReceipt:
    """A provider's acceptance of submitted CD information."""

    # The provider's name for the record, such as GNUDB's "rock/0a0b0c0d".
    record: str
    revision: int
    # The provider's own answer.
    message: str


@runtime_checkable
class MetadataSubmitter(Protocol):
    def check(
        self, record: DiscRecord, *, placeholders: frozenset[str] = frozenset()
    ) -> None:
        """Raise SubmissionRefused when the provider would not take the record."""
        ...

    def submit(
        self,
        layout: DiscLayout,
        record: DiscRecord,
        cancel: CancellationToken,
        *,
        placeholders: frozenset[str] = frozenset(),
    ) -> SubmissionReceipt: ...


class ArtworkProvider(Protocol):
    def choices(
        self, release_id: str, cancel: CancellationToken, *, mode: FetchMode
    ) -> tuple[CoverChoice, ...]: ...

    def fetch(
        self, choice: CoverChoice, cancel: CancellationToken, *, mode: FetchMode
    ) -> Artwork: ...
