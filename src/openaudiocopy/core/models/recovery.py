"""Read strategy, bounded recovery policy and source-consistency evidence."""

from dataclasses import dataclass
from enum import StrEnum

from .units import SampleRange

RECOVERY_ROUND = 16


class ReadMode(StrEnum):
    SEQUENTIAL = "sequential"
    SECURE = "secure"


class RecoveryQuality(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @property
    def attempts(self) -> int:
        # Reading budgets are expressed in 16-read rounds.
        return {self.LOW: 16, self.MEDIUM: 32, self.HIGH: 64}[self]


@dataclass(frozen=True, slots=True)
class SecureSettings:
    quality: RecoveryQuality = RecoveryQuality.MEDIUM
    align_reads: bool = False
    bypass_cache: bool = True
    use_c2: bool = False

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
    accuracy against the original recording. AccurateRip is separate evidence.
    Recovered ranges identify whole reading blocks that needed extra work.
    """

    status: RecoveryStatus = RecoveryStatus.NOT_RUN
    attempts: int = 0
    independent_reads: int = 0
    nonfresh_reads: int = 0
    read_errors: int = 0
    c2_marked_frames: int = 0
    shifted_reads: int = 0
    alignment_rejections: int = 0
    recovered_ranges: tuple[SampleRange, ...] = ()
    unresolved_ranges: tuple[SampleRange, ...] = ()
    partial_overlap_reads: int = 0
    boundary_limited_ranges: tuple[SampleRange, ...] = ()
    reconstructed_spans: tuple[ReconstructedSpan, ...] = ()
    reconstructed_frames: int = 0
    omitted_provenance_spans: int = 0
    baseline_sectors: int = 0
    requested_sectors: int = 0


class RecoveryPhase(StrEnum):
    CHECKING = "Checking reads"
    REREADING = "Rereading"
    RECOVERED = "Recovered"


@dataclass(frozen=True, slots=True)
class RecoveryProgress:
    """One block's acquisition state, including its ordinary comparison reads.

    CHECKING never indicates an error. REREADING means extra work is required;
    RECOVERED clears that active indication once the block has consensus.
    """

    source: SampleRange
    attempt: int
    limit: int
    total_attempts: int
    unresolved_frames: int
    phase: RecoveryPhase


NO_RECOVERY = RecoveryReport()
