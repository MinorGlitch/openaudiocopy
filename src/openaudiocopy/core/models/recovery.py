"""Read strategy, secure rereading settings, progress and results."""

from dataclasses import dataclass
from enum import StrEnum

from .units import SampleRange

# Commands in one rereading round.
RECOVERY_ROUND = 16


class ReadMode(StrEnum):
    SEQUENTIAL = "sequential"
    SECURE = "secure"


class RecoveryQuality(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    EXTENDED = "extended"

    @property
    def rounds(self) -> int:
        """Rereading rounds a block may use before it is delivered as it stands."""
        return {self.LOW: 1, self.MEDIUM: 3, self.HIGH: 5, self.EXTENDED: 8}[self]


@dataclass(frozen=True, slots=True)
class SecureSettings:
    quality: RecoveryQuality = RecoveryQuality.MEDIUM
    # The drive lacks accurate stream. Recorded for the log; reads from such a
    # drive are checked against the preceding audio like any other.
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
    SUSPICIOUS = "Suspicious positions"


@dataclass(frozen=True, slots=True)
class DisplacedReads:
    """Rereads of one block that returned intact audio from another position."""

    source: SampleRange
    # One entry per read: stereo frames from its address to where its audio
    # lies in the delivered audio. Negative is earlier on the disc.
    displacements: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    """Ranges are source disc frames before fixed sample correction.

    Agreement between reads is not accuracy against the original recording.
    AccurateRip and CTDB compare the result with external databases.
    """

    status: RecoveryStatus = RecoveryStatus.NOT_RUN
    read_commands: int = 0
    read_errors: int = 0
    nonfresh_reads: int = 0
    c2_marked_frames: int = 0
    # Blocks that needed rereading, whatever the outcome.
    reread_ranges: tuple[SampleRange, ...] = ()
    # Frames delivered without a clear majority, or out of step with the
    # audio before them.
    suspicious_ranges: tuple[SampleRange, ...] = ()
    displaced_reads: tuple[DisplacedReads, ...] = ()


class RecoveryPhase(StrEnum):
    REREADING = "Rereading"
    RECOVERED = "Recovered"
    SUSPICIOUS = "Suspicious"


@dataclass(frozen=True, slots=True)
class RecoveryProgress:
    """One block's rereading state after a command or at its end.

    Attempt counts the block's rereading commands against the most it may use.
    Open frames have no confirmed value yet.
    """

    source: SampleRange
    attempt: int
    limit: int
    open_frames: int
    phase: RecoveryPhase


@dataclass(frozen=True, slots=True)
class ReadObservation:
    """One block's state after its ordinary reads and after each round.

    A block reread ahead reports its rounds in place of its ordinary reads,
    and a block read sector by sector reports once more when that is done.
    A sweep whose ordinary reads keep failing is reported as a whole while
    it is read. Speed control and the skip-on-error policy act on it; it
    selects no audio.
    """

    source: SampleRange
    # Commands the block has used, and the most its rounds may use. Reading
    # it sector by sector can take more. For a sweep: the commands of its
    # ordinary reads issued so far, and all of them.
    attempt: int
    limit: int
    # Rereading rounds completed; none after the ordinary reads.
    rounds: int
    read_errors: int
    # Frames without a confirmed value. For a sweep: the frames of blocks
    # whose commands failed since the sweep began or was last reported.
    open_frames: int
    # The block is finished: every frame is confirmed, or its rounds are spent.
    # A sweep is settled when all its ordinary reads are made.
    settled: bool
    # Every read reported here was made at the drive's current speed: none
    # before the latest speed change.
    at_current_speed: bool
    # The ordinary reads of a sweep, reported before any block is delivered.
    sweep: bool

    @property
    def problem(self) -> bool:
        return self.attempt > 0 and (self.open_frames > 0 or self.read_errors > 0)


NO_RECOVERY = RecoveryReport()
