"""Read strategy, bounded recovery policy and read agreement results."""

from dataclasses import dataclass
from enum import StrEnum

from .units import SampleRange

RECOVERY_CLEAN_READS = 3
RECOVERY_ROUND = 16
RECOVERY_AGREEMENTS = 6


class ReadMode(StrEnum):
    SEQUENTIAL = "sequential"
    SECURE = "secure"


class RecoveryQuality(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    EXTENDED = "extended"

    @property
    def attempts(self) -> int:
        # Reading budgets are expressed in 16-read rounds.
        return {self.LOW: 16, self.MEDIUM: 32, self.HIGH: 64, self.EXTENDED: 128}[self]


@dataclass(frozen=True, slots=True)
class SecureSettings:
    quality: RecoveryQuality = RecoveryQuality.MEDIUM
    align_reads: bool = False
    bypass_cache: bool = True
    use_c2: bool = False

    @property
    def clean_reads(self) -> int:
        return 1 if self.use_c2 else 2

    def __post_init__(self) -> None:
        if not isinstance(self.quality, RecoveryQuality):
            raise ValueError("Unknown recovery quality")

        if any(
            type(v) is not bool
            for v in (self.align_reads, self.bypass_cache, self.use_c2)
        ):
            raise ValueError("Secure read features must be boolean")


class RecoveryStatus(StrEnum):
    NOT_RUN = "Not run"
    CONSISTENT = "Consistent reads"
    C2_CLEAN = "No C2 errors detected"
    RECOVERED = "Recovered by rereading"
    UNRESOLVED = "Unresolved"
    INCOMPLETE = "Incomplete recovery"


@dataclass(frozen=True, slots=True)
class FragmentSource:
    """Original acquisition and 16-bit word offset, including channel phase."""

    acquisition_id: int
    read_start: int
    word_offset: int


@dataclass(frozen=True, slots=True)
class ReconstructedSpan:
    source: SampleRange
    observations: tuple[FragmentSource, ...]


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    """Ranges use source disc frames before fixed sample correction.

    Consistency establishes agreement between independent acquisitions, not
    accuracy against the original recording. AccurateRip compares checksums
    against an external database.
    Recovered ranges identify whole reading blocks that needed extra work.
    """

    status: RecoveryStatus = RecoveryStatus.NOT_RUN
    attempts: int = 0
    independent_reads: int = 0
    nonfresh_reads: int = 0
    read_errors: int = 0
    # Subset of read_errors that failed while clearing the cache, before audio.
    cache_read_errors: int = 0
    c2_marked_frames: int = 0
    shifted_reads: int = 0
    alignment_rejections: int = 0
    recovered_ranges: tuple[SampleRange, ...] = ()
    unresolved_ranges: tuple[SampleRange, ...] = ()
    partial_overlap_reads: int = 0
    boundary_limited_ranges: tuple[SampleRange, ...] = ()
    reconstructed_spans: tuple[ReconstructedSpan, ...] = ()
    reconstructed_frames: int = 0
    omitted_source_spans: int = 0
    baseline_sectors: int = 0
    requested_sectors: int = 0
    reused_frames: int = 0
    # Source frames selected despite clean, placed conflicting values.
    # A compacted history can cover additional frames conservatively.
    # Historical evidence from completed recovery checks:
    # later withdrawal, retry or database repair does not erase these checks.
    conflicting_read_ranges: tuple[SampleRange, ...] = ()
    conflicting_ranges_compacted: bool = False
    # Positive competing sample-order evidence does not require a positioned
    # alternative stereo value. Absolute source frames, before read correction.
    conflicting_order_ranges: tuple[SampleRange, ...] = ()
    conflicting_order_ranges_compacted: bool = False


class RecoveryPhase(StrEnum):
    CHECKING = "Checking reads"
    REREADING = "Rereading"
    RECOVERED = "Recovered"


@dataclass(frozen=True, slots=True)
class RecoveryProgress:
    """One block's acquisition state, including its ordinary comparison reads.

    Attempt and limit belong to the original region shared by all its children.
    Source and unresolved frames describe the child currently being checked.
    CHECKING never indicates an error. REREADING means extra work is required;
    RECOVERED clears that active indication once the block has agreement.
    """

    source: SampleRange
    attempt: int
    limit: int
    total_attempts: int
    unresolved_frames: int
    phase: RecoveryPhase


@dataclass(frozen=True, slots=True)
class ReadObservation:
    """Per-block read statistics for speed control, separate from audio selection.

    Unresolved frames and support describe provisional whole-frame votes.
    Ordering is None until checked, True when unresolved and False when confirmed.
    Recent matching reads count consecutive clean, independently acquired sequences
    whose positions can be established. That count can increase while older
    conflicting reads still prevent a majority. Neither diagnostic accepts audio;
    the clean-read confirmation or recovery round makes that decision.
    PCM disagreement requires a fresh, placed candidate with different audio;
    command failures alone cannot establish it.
    """

    source: SampleRange
    attempt: int
    limit: int
    elapsed_seconds: float
    independent_reads: int
    placed_reads: int
    minimum_support: int
    maximum_deficit: int
    unresolved_frames: int
    read_errors: int
    alignment_failures: int
    c2_marked_frames: int
    recovering: bool
    accepted: bool
    new_problem: bool = False
    nonfresh_reads: int = 0
    rejected_rounds: int = 0
    recent_matching_reads: int = 0
    ordering_unresolved: bool | None = None
    pcm_disagreement: bool = False
    cache_read_errors: int = 0

    @property
    def remaining_attempts(self) -> int:
        return self.limit - self.attempt


NO_RECOVERY = RecoveryReport()
