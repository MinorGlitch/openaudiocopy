"""Native records cross the provider boundary; remote payloads stay in adapters."""

from dataclasses import dataclass, field
from typing import Protocol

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
class MetadataCandidate:
    record: DiscRecord
    source: str
    description: str
    release_id: str = ""
    medium: int = 1
    library_id: str | None = None
    details: ReleaseDetails = field(default_factory=ReleaseDetails)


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


class MetadataProvider(Protocol):
    def lookup(
        self, layout: DiscLayout, cancel: CancellationToken, *, mode: FetchMode
    ) -> LookupResult: ...


class ArtworkProvider(Protocol):
    def choices(
        self, release_id: str, cancel: CancellationToken, *, mode: FetchMode
    ) -> tuple[CoverChoice, ...]: ...

    def fetch(
        self, choice: CoverChoice, cancel: CancellationToken, *, mode: FetchMode
    ) -> Artwork: ...
