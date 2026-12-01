"""Portable layout discovery records and the optional addressed-Q read port."""

import math
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .subchannel import QPosition


@runtime_checkable
class SubchannelSession(Protocol):
    @property
    def layout(self) -> DiscLayout: ...

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes: ...


@runtime_checkable
class PositionSession(Protocol):
    def read_position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]: ...


class PositionSource(Protocol):
    def read(self, address: int, *, fresh: bool) -> QPosition: ...

    def reread(self, address: int) -> QPosition:
        """Read a sector again from the disc, not from what the drive buffered."""
        ...

    def reset(self) -> None: ...


@dataclass(frozen=True, slots=True)
class DiscoveryPolicy:
    attempts_per_sector: int = 3
    max_queries: int = 12000
    timeout_seconds: float = 180.0
    confirmations: int = 2
    boundary_repetitions: int = 1

    def __post_init__(self) -> None:
        if (
            type(self.attempts_per_sector) is not int
            or not 1 <= self.attempts_per_sector <= 10
            or type(self.max_queries) is not int
            or not 1 <= self.max_queries <= 100000
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
            or type(self.confirmations) is not int
            or not 1 <= self.confirmations <= 3
            or type(self.boundary_repetitions) is not int
            or self.boundary_repetitions not in (1, 3)
        ):
            raise ValueError("Invalid discovery work limits")


@dataclass(frozen=True, slots=True)
class LayoutIssue:
    track_number: int
    message: str


@dataclass(frozen=True, slots=True)
class DiscoveryProgress:
    track_number: int
    stage: str
    queries: int
    index_number: int | None = None


@dataclass(frozen=True, slots=True)
class LayoutDiscoveryResult:
    layout: DiscLayout
    issues: tuple[LayoutIssue, ...] = ()
    method: str | None = None

    @property
    def complete(self) -> bool:
        return all(
            track.pregap_known and track.indices_complete
            for track in self.layout.tracks
        )


class InconclusiveLayout(Exception):
    """Position reports do not locate the track boundary; do not guess it."""


class UnplacedBoundary(InconclusiveLayout):
    """Several sectors without a position frame lie across a transition."""

    def __init__(self, first: int, end: int) -> None:
        super().__init__(f"No usable position Q inside sectors {first}–{end}")
        # Every sector before this one is known to precede the transition.
        self.first = first


class NoPositionFrame(InconclusiveLayout):
    """The sector holds a catalog-number or ISRC frame, which has no position.

    That is what the disc holds there, so reading the sector again returns
    the same frame.
    """

    def __init__(self, address: int) -> None:
        super().__init__(f"Sector {address} holds no position frame")


class WorkLimitReached(InconclusiveLayout):
    """Discovery spent its queries or time; reading elsewhere cannot help."""

    def __init__(self) -> None:
        super().__init__("Layout discovery reached its work limit")
