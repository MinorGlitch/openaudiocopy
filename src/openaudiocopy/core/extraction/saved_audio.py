"""Saved read blocks are source audio, never new drive observations."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from openaudiocopy.core.c2 import valid_masks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)

# One predecessor and one following recovery episode, without discarding votes.
MAX_PREVIOUS_ATTEMPTS = 2 * max(quality.attempts for quality in RecoveryQuality)


class SavedReadStatus(StrEnum):
    OBSERVED = "Sequential read"
    ACCEPTED = "Accepted by secure reading"
    CANDIDATE = "Unconfirmed candidate"


@dataclass(frozen=True, slots=True)
class ReadWork:
    """Actual acquisitions spent by one original region, including its children."""

    source: SampleRange
    attempts: int

    def __post_init__(self) -> None:
        if (
            not self.source.frames
            or self.source.start % FRAMES_PER_SECTOR
            or self.source.end % FRAMES_PER_SECTOR
            or type(self.attempts) is not int
            or self.attempts < 0
        ):
            raise ValueError("Invalid recovery work")


@dataclass(frozen=True, slots=True)
class SavedReadWork:
    kind: ReadPass
    track: int
    work: ReadWork


@dataclass(frozen=True, slots=True)
class SavedReadBlock:
    kind: ReadPass
    track: int
    source: SampleRange
    offset: int
    sha256: str
    status: SavedReadStatus
    unresolved: tuple[SampleRange, ...] = ()
    independent: bool = False


@dataclass(frozen=True, slots=True)
class SavedAudio:
    path: Path
    device: int
    inode: int
    size: int
    plan_key: str
    blocks: tuple[SavedReadBlock, ...]
    work: tuple[SavedReadWork, ...]
    attempts: tuple[SavedReadAttempt, ...] = ()
    output_hashes: tuple[tuple[Path, str], ...] = ()
    previous_read: SavedPreviousRead | None = None


@dataclass(frozen=True, slots=True)
class SavedObservation:
    start: SectorAddress
    offset: int
    frames: int
    sha256: str
    c2_masks_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class SavedPreviousRead:
    kind: ReadPass
    track: int
    source: SampleRange
    attempts: int
    observations: tuple[SavedObservation, ...]
    pcm_offset: int
    pcm_sha256: str
    completed_read_count: int
    subdivision_reads: tuple[int, ...]

    def __post_init__(self) -> None:
        _validate_subdivisions(self.subdivision_reads, len(self.observations))
        _validate_previous(
            self.source,
            self.attempts,
            len(self.observations),
            self.completed_read_count,
        )
        if (
            type(self.pcm_offset) is not int
            or self.pcm_offset < 0
            or len(self.pcm_sha256) != 64
            or any(
                type(item.frames) is not int
                or not 1 <= item.frames <= 64 * FRAMES_PER_SECTOR
                or type(item.offset) is not int
                or item.offset < 0
                for item in self.observations
            )
        ):
            raise ValueError("Invalid previous-read PCM record")


@dataclass(frozen=True, slots=True)
class PreviousRead:
    source: SampleRange
    pcm: bytes
    attempts: int
    observations: tuple[ReadBlock, ...]
    completed_read_count: int
    subdivision_reads: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        _validate_subdivisions(self.subdivision_reads, len(self.observations))
        _validate_previous(
            self.source,
            self.attempts,
            len(self.observations),
            self.completed_read_count,
        )
        if len(self.pcm) != self.source.frames * 4 or any(
            not block.fresh
            or not block.pcm
            or len(block.pcm) % 4
            or len(block.pcm) > 64 * FRAMES_PER_SECTOR * 4
            or (
                block.c2_masks is not None
                and not valid_masks(block.c2_masks, len(block.pcm) // 4)
            )
            for block in self.observations
        ):
            raise ValueError("Invalid previous-read original PCM")
        identifiers = {block.acquisition_id for block in self.observations}
        if None in identifiers or len(identifiers) != len(self.observations):
            raise ValueError("Previous reads require distinct original acquisitions")


def _validate_previous(
    source: SampleRange, attempts: int, observations: int, completed_read_count: int
) -> None:
    if (
        source.frames != FRAMES_PER_SECTOR
        or source.start % FRAMES_PER_SECTOR
        or type(attempts) is not int
        or observations < 1
        or not observations <= attempts <= MAX_PREVIOUS_ATTEMPTS
        or type(completed_read_count) is not int
        or not 1 <= completed_read_count <= observations
    ):
        raise ValueError("Invalid previous-read history")


@dataclass(frozen=True, slots=True)
class SavedReadAttempt:
    kind: ReadPass
    track: int
    source: SampleRange
    attempts: int
    observations: tuple[SavedObservation, ...]
    unresolved: tuple[SampleRange, ...]
    # Leading observations came from a parent with a different requested start.
    # Their suffixes must be placed before they can vote at the child boundary.
    # Required in saved records: missing placement history cannot default to zero.
    inherited_reads: int
    subdivision_reads: tuple[int, ...]
    position_disputed: bool
    # An interrupted comparison must not turn a known problem into a clean read.
    recovering: bool
    assessed: bool = False
    check_after_reads: int | None = None
    rejected_rounds: int = 0
    needs_following_context: bool = False
    cache_read_errors: int = 0
    rejected_originals: int = 0
    split_pending: bool = False

    def __post_init__(self) -> None:
        _validate_recovery_decision(self)
        _validate_cache_failures(
            self.attempts, len(self.observations), self.cache_read_errors
        )
        if type(self.recovering) is not bool:
            raise ValueError("Invalid recovery state")
        if type(self.position_disputed) is not bool:
            raise ValueError("Invalid read-position uncertainty")
        if type(self.needs_following_context) is not bool:
            raise ValueError("Invalid recovery context setting")
        if type(self.inherited_reads) is not int or not (
            0 <= self.inherited_reads <= len(self.observations)
        ):
            raise ValueError("Invalid inherited read count")


@dataclass(frozen=True, slots=True)
class UnresolvedRead:
    source: SampleRange
    attempts: int
    observations: tuple[ReadBlock, ...]
    unresolved: tuple[SampleRange, ...]
    recovering: bool
    assessed: bool = False
    check_after_reads: int | None = None
    rejected_rounds: int = 0
    inherited_reads: int = 0
    subdivision_reads: tuple[int, ...] = ()
    needs_following_context: bool = False
    position_disputed: bool = False
    cache_read_errors: int = 0
    rejected_originals: int = 0
    split_pending: bool = False

    def __post_init__(self) -> None:
        _validate_recovery_decision(self)
        _validate_cache_failures(
            self.attempts, len(self.observations), self.cache_read_errors
        )
        if type(self.recovering) is not bool:
            raise ValueError("Invalid recovery state")
        if type(self.position_disputed) is not bool:
            raise ValueError("Invalid read-position uncertainty")
        if type(self.needs_following_context) is not bool:
            raise ValueError("Invalid recovery context setting")
        if type(self.inherited_reads) is not int or not (
            0 <= self.inherited_reads <= len(self.observations)
        ):
            raise ValueError("Invalid inherited read count")


def subdivision_boundaries(
    reading: SavedReadAttempt | UnresolvedRead,
) -> tuple[int, ...]:
    """Freeze the acquisition cohorts before handing originals to a child."""
    counts = {
        *reading.subdivision_reads,
        reading.inherited_reads,
        len(reading.observations),
    }
    return tuple(sorted(counts - {0}))


def _validate_subdivisions(boundaries: tuple[int, ...], count: int) -> None:
    previous = 0
    if type(boundaries) is not tuple:
        raise ValueError("Invalid subdivision observation boundaries")
    for boundary in boundaries:
        if type(boundary) is not int or not previous < boundary <= count:
            raise ValueError("Invalid subdivision observation boundaries")
        previous = boundary


def _validate_recovery_decision(reading: SavedReadAttempt | UnresolvedRead) -> None:
    _validate_subdivisions(reading.subdivision_reads, len(reading.observations))
    if type(reading.rejected_originals) is not int or not (
        0 <= reading.rejected_originals <= len(reading.observations)
    ):
        raise ValueError("Invalid count of originals at a partial contradiction")
    if type(reading.split_pending) is not bool or (
        reading.split_pending
        and (
            not reading.recovering
            or not reading.unresolved
            or reading.check_after_reads is not None
            or reading.source.start % FRAMES_PER_SECTOR
            or reading.source.end % FRAMES_PER_SECTOR
            or reading.source.frames <= FRAMES_PER_SECTOR
            or not reading.attempts
        )
    ):
        raise ValueError("Invalid pending subdivision")


def _validate_cache_failures(attempts: int, observations: int, failures: int) -> None:
    if type(failures) is not int or not 0 <= failures <= attempts - observations:
        raise ValueError("Invalid cache-clearing failure count")


class SavedReading(Protocol):
    def snapshot(self) -> SavedAudio: ...

    def read_work(self) -> tuple[ReadWork, ...]: ...

    def save_work(self, work: ReadWork, cancel: CancellationToken) -> None: ...

    def previous_read(
        self, media_id: str, cancel: CancellationToken
    ) -> PreviousRead | None: ...

    def save_previous_read(
        self, previous: PreviousRead, cancel: CancellationToken
    ) -> None: ...

    def reject_previous_read(
        self,
        previous: PreviousRead,
        cancel: CancellationToken,
        *,
        position_disputed: bool = False,
    ) -> None: ...

    def observation(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> tuple[bytes, bool] | None: ...

    def save_observation(self, block: ReadBlock, cancel: CancellationToken) -> None: ...

    def flush(self) -> None: ...

    """One track and pass, with reuse restricted to accepted audio."""

    def accepted(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes | None: ...

    def accepted_portions(
        self, source: SampleRange, cancel: CancellationToken
    ) -> tuple[PcmBlock, ...]: ...

    def accepted_ranges(
        self, source: SampleRange, cancel: CancellationToken
    ) -> tuple[SampleRange, ...]: ...

    def save_confirmed(
        self, portions: tuple[PcmBlock, ...], cancel: CancellationToken
    ) -> None: ...

    def replace_confirmed(
        self,
        source: SampleRange,
        portions: tuple[PcmBlock, ...],
        cancel: CancellationToken,
        *,
        settle: bool = True,
    ) -> None: ...

    def invalidate_accepted(
        self, source: SampleRange, cancel: CancellationToken
    ) -> None: ...

    def replace_complete(
        self, source: SampleRange, pcm: bytes, cancel: CancellationToken
    ) -> None: ...

    def save(
        self,
        start: SectorAddress,
        pcm: bytes,
        cancel: CancellationToken,
        *,
        unresolved: tuple[SampleRange, ...] = (),
    ) -> None: ...

    def previous(
        self, source: SampleRange, media_id: str, cancel: CancellationToken
    ) -> UnresolvedRead | None: ...

    def failed(self, attempt: UnresolvedRead, cancel: CancellationToken) -> None: ...

    def pending_checks(self, source: SampleRange) -> tuple[SampleRange, ...]: ...

    def prepare_range(self, source: SampleRange, cancel: CancellationToken) -> None: ...

    def pending_boundaries(
        self, source: SampleRange
    ) -> tuple[SampleFramePosition, ...]: ...

    def subdivide(
        self,
        source: SampleRange,
        children: tuple[SampleRange, ...],
        cancel: CancellationToken,
        *,
        check_after_reads: int | None = None,
    ) -> None: ...
