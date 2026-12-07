"""Job values are immutable and safe to hand across a UI thread boundary."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.checksums import ChecksumResult
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.disc import DiscLayout, DriveInfo
from openaudiocopy.core.models.drive_speed import DriveControlReport
from openaudiocopy.core.models.edges import EdgeObservation
from openaudiocopy.core.models.encoding import EncoderConfiguration, OutputPreset
from openaudiocopy.core.models.measurements import ExtractionMeasurements
from openaudiocopy.core.models.normalization import (
    NormalizationSettings,
)
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AlbumMetadata, AudioFile, OutputMode
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.models.recovery import (
    NO_RECOVERY,
    RecoveryProgress,
    RecoveryReport,
)
from openaudiocopy.core.models.units import SampleFrameCount, SampleRange
from openaudiocopy.core.models.verification import NOT_VERIFIED, VerificationResult
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.output_paths import OutputSet
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.core.verification.ctdb.model import CTDBPassResult
from openaudiocopy.core.verification.ctdb.submission import SubmissionResult


class JobPhase(StrEnum):
    PREPARING = "Preparing"
    TESTING = "Testing"
    READING = "Reading"
    PROCESSING = "Normalizing"
    TRIMMING = "Removing silence"
    WRITING = "Writing WAV"
    CHECKING = "Checking output"
    FINALIZING = "Finalizing"
    ENCODING = "Encoding outputs"
    COMPLETED = "Completed"
    CANCELLED = "Cancelled"
    FAILED = "Failed"


TERMINAL_PHASES = frozenset((JobPhase.COMPLETED, JobPhase.CANCELLED, JobPhase.FAILED))


class TrackStatus(StrEnum):
    NOT_STARTED = "Not started"
    TESTED = "Tested"
    EXTRACTED = "Read; awaiting output"
    WRITTEN = "Written"
    CANCELLED = "Cancelled"
    SKIPPED = "Skipped"
    FAILED = "Failed"


class PassStatus(StrEnum):
    NOT_STARTED = "Not started"
    READING = "Reading"
    COMPLETE = "Complete"
    SKIPPED = "Skipped"
    CANCELLED = "Cancelled"
    FAILED = "Failed"


class LengthError(StrEnum):
    """A completed read whose sample count differs from the planned output."""

    MISSING_SAMPLES = "Missing samples"
    TOO_MANY_SAMPLES = "Too many samples"


class PassComparison(StrEnum):
    NOT_RUN = "Not run"
    MATCH = "Match"
    MISMATCH = "Mismatch"
    INCOMPLETE = "Incomplete"
    NOT_COMPARABLE = "Not comparable"
    UNCONFIRMED = "Matching checksums; read independence unconfirmed"


@dataclass(frozen=True, slots=True)
class PassResult:
    kind: ReadPass
    status: PassStatus
    digest: PcmDigest | None = None
    checksums: tuple[ChecksumResult, ...] = ()
    missing_ranges: tuple[SampleRange, ...] = ()
    # Unavailable output samples left out of the file, without silence.
    omitted_ranges: tuple[SampleRange, ...] = ()
    # Source frames of commands that returned audio from another position.
    position_failures: tuple[SampleRange, ...] = ()
    length_error: LengthError | None = None
    recovery: RecoveryReport = NO_RECOVERY
    accuraterip: VerificationResult = NOT_VERIFIED
    independent: bool = False
    duration_seconds: float = 0.0
    read_commands: int = 0
    nonfresh_commands: int = 0
    source_peak: int | None = None
    edges: tuple[EdgeObservation, ...] = ()


@dataclass(frozen=True, slots=True)
class FilePassResult:
    """One file pass: source audio and rendered PCM before publication/encoding."""

    file: AudioFile
    kind: ReadPass
    status: PassStatus = PassStatus.NOT_STARTED
    digest: PcmDigest | None = None
    source_digest: PcmDigest | None = None
    processing: ProcessingResult | None = None
    measurements: ExtractionMeasurements = ExtractionMeasurements()


@dataclass(frozen=True, slots=True)
class TrackResult:
    number: int
    title: str
    status: TrackStatus = TrackStatus.NOT_STARTED
    output: Path | None = None
    output_checked: bool = False
    file_range: SampleRange | None = None
    passes: tuple[PassResult, ...] = ()
    comparison: PassComparison = PassComparison.NOT_RUN
    # Source frames of the comparison blocks whose Test and Copy audio differ.
    test_copy_differences: tuple[SampleRange, ...] = ()

    def pass_result(self, kind: ReadPass) -> PassResult | None:
        return next((p for p in self.passes if p.kind == kind), None)

    @property
    def digest(self) -> PcmDigest | None:
        return self.passes[-1].digest if self.passes else None

    @property
    def checksums(self) -> tuple[ChecksumResult, ...]:
        return tuple(c for p in self.passes for c in p.checksums)

    @property
    def accuraterip(self) -> VerificationResult:
        return self.passes[-1].accuraterip if self.passes else NOT_VERIFIED

    @property
    def recovery(self) -> RecoveryReport:
        return self.passes[-1].recovery if self.passes else NO_RECOVERY

    @property
    def missing_ranges(self) -> tuple[SampleRange, ...]:
        return self.passes[-1].missing_ranges if self.passes else ()


@dataclass(frozen=True, slots=True)
class RunDetails:
    version: str
    started_at: str
    finished_at: str
    drive: DriveInfo
    layout: DiscLayout
    settings: ExtractionSettings
    album: AlbumMetadata
    output_mode: OutputMode
    presets: tuple[OutputPreset, ...] = ()
    catalog: CatalogSettings | None = None
    normalization: NormalizationSettings = NormalizationSettings()
    trim_silence: bool = False
    encoder_configurations: tuple[EncoderConfiguration, ...] = ()
    keep_wave: bool = False
    report_checksum: bool = True
    private_report_paths: bool = True
    report_frames: bool = False
    eac_log_compatibility: bool = False
    # The WAV files and each preset's files, with their folders.
    output_sets: tuple[OutputSet, ...] = ()


@dataclass(frozen=True, slots=True)
class EncodingOutcome:
    path: Path
    preset: str
    codec: str
    status: str
    error: str
    version: str
    executable_sha256: str
    attempts: int
    validation: CodecValidation | None = None


@dataclass(frozen=True, slots=True)
class OutputFileResult:
    """Rendered PCM digest plus separate validation of the published container."""

    path: Path
    digest: PcmDigest
    track_numbers: tuple[int, ...]
    checked: bool = True
    preset: str | None = None
    encoder_version: str | None = None
    encoder_sha256: str | None = None
    source_filename: str | None = None
    processing: ProcessingResult | None = None
    validation: CodecValidation | None = None


@dataclass(frozen=True, slots=True)
class OutputError:
    """A planned output file that could not be written or validated."""

    path: Path
    message: str


@dataclass(frozen=True, slots=True)
class PresetLog:
    """The report of an additional output preset and the log that holds it.

    The report is appended to the log of its folder: the album log, or the log
    of an earlier preset in the same folder; otherwise it starts its own log.
    """

    preset: str
    path: Path


@dataclass(frozen=True, slots=True)
class JobFailure:
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class JobResult:
    job_id: str
    phase: JobPhase
    virtual_source: bool
    tracks: tuple[TrackResult, ...]
    directory: Path | None
    failure: JobFailure | None = None
    offset_description: str = "Manual extraction setting"
    outputs: tuple[OutputFileResult, ...] = ()
    cue_sheets: tuple[Path, ...] = ()
    warnings: tuple[str, ...] = ()
    encoding_tasks: tuple[str, ...] = ()
    retained_audio: tuple[Path, ...] = ()
    operation: ExtractionOperation = ExtractionOperation.COPY
    details: RunDetails | None = None
    log_path: Path | None = None
    preset_logs: tuple[PresetLog, ...] = ()
    # Existing logs that are not UTF-16 text; a numbered log was written instead.
    unappendable_logs: tuple[Path, ...] = ()
    output_errors: tuple[OutputError, ...] = ()
    encodings: tuple[EncodingOutcome, ...] = ()
    ctdb: tuple[CTDBPassResult, ...] = ()
    # None when no submission was attempted.
    ctdb_submission: SubmissionResult | None = None
    repair_audio: RepairAudio | None = None
    file_passes: tuple[FilePassResult, ...] = ()
    drive_control: DriveControlReport = DriveControlReport()
    playlists: tuple[Path, ...] = ()
    # The cover image written into the album folder, as EAC's ID3 Tag page sets.
    cover_images: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class JobProgress:
    job_id: str
    sequence: int
    phase: JobPhase
    track_number: int | None
    track_done: SampleFrameCount
    track_total: SampleFrameCount
    work_done: int
    work_total: int
    message: str
    recovery: RecoveryProgress | None = None
    track_result: TrackResult | None = None
    filename: str | None = None
