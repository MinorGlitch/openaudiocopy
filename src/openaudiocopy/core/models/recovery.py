"""Read strategy, secure rereading settings, progress and results."""

from dataclasses import dataclass
from enum import StrEnum

from .units import SampleRange

# Commands in one rereading round.
RECOVERY_ROUND = 16


class ReadMode(StrEnum):
    """EAC's read modes.

    Burst reads each sector once. Fast, EAC's synchronized mode, lines each
    read up with the audio before it. Secure and Paranoid read everything at
    least twice and reread what differs; Paranoid, EAC's oldest secure mode,
    does so block by block and always lines reads up.
    """

    SEQUENTIAL = "sequential"
    FAST = "fast"
    SECURE = "secure"
    PARANOID = "paranoid"

    @property
    def secure(self) -> bool:
        """Whether the secure reader checks the audio."""
        return self in (ReadMode.SECURE, ReadMode.PARANOID)

    @property
    def label(self) -> str:
        """EAC's name for the mode, as its log writes it."""
        return {
            ReadMode.SEQUENTIAL: "Burst",
            ReadMode.FAST: "Fast",
            ReadMode.SECURE: "Secure",
            ReadMode.PARANOID: "Paranoid",
        }[self]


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
    # The drive lacks accurate stream: its commands begin some frames from
    # their address. Each command then reads guard sectors as well and its
    # audio is aligned to audio already known. Not available together with C2.
    align_reads: bool = False
    bypass_cache: bool = True
    use_c2: bool = False
    # Paranoid mode reads each block twice in a row instead of reading long
    # stretches twice, so the cache is cleared before each second reading.
    block_by_block: bool = False

    @property
    def clean_reads(self) -> int:
        return 1 if self.use_c2 else 2

    def __post_init__(self) -> None:
        if not isinstance(self.quality, RecoveryQuality):
            raise ValueError("Unknown recovery quality")

        if any(
            type(v) is not bool
            for v in (
                self.align_reads,
                self.bypass_cache,
                self.use_c2,
                self.block_by_block,
            )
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


class PositionSource(StrEnum):
    """What gave reading its sample position where no usable audio preceded it."""

    # Trial reads made in this pass.
    TRIAL_READS = "trial_reads"
    # The audio a pass before delivered up to the sector. No trial reads.
    EARLIER_AUDIO = "earlier_audio"
    # The position a pass before took from trial reads of the same sectors.
    # No trial reads in this pass; the trial distances are that pass's.
    EARLIER_POSITION = "earlier_position"


@dataclass(frozen=True, slots=True)
class StartSynchronisation:
    """How reading took its sample position where no usable audio preceded it."""

    # The first sector of the audio that the commands after it were aligned to.
    sector: int
    # Stereo frames from where the first read of that audio began to where
    # each trial read began. None for a trial that failed or was not found.
    trial_offsets: tuple[int | None, ...] = ()
    # Their rounded mean, taken as the position.
    offset_frames: int = 0
    source: PositionSource = PositionSource.TRIAL_READS


@dataclass(frozen=True, slots=True)
class ReadAlignment:
    """What aligning a pass's commands found on a drive without accurate stream."""

    # Commands whose audio began away from their address, and the range of
    # those distances in stereo frames. Negative is earlier on the disc.
    shifted_reads: int = 0
    minimum_shift_frames: int = 0
    maximum_shift_frames: int = 0
    # Commands in which the known audio was found nowhere. Their audio was
    # placed at its nearest match.
    unmatched_reads: int = 0
    # Commands that began too early or late to hold all their audio at an
    # edge of the readable audio. They count as no read.
    incomplete_reads: int = 0
    synchronisations: tuple[StartSynchronisation, ...] = ()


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
    # Suspicious audio that stayed out of step with the audio before it: the
    # drive read one of the blocks from another position. The log reports it
    # as a timing problem.
    out_of_step_ranges: tuple[SampleRange, ...] = ()
    displaced_reads: tuple[DisplacedReads, ...] = ()
    # None when the pass's commands were not aligned.
    alignment: ReadAlignment | None = None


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
