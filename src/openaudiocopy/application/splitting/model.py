"""File-job configuration and results, with no optical read or verification state."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.cue.model import CueDocument, SplitMode
from openaudiocopy.core.cue.planning import SplitLayout
from openaudiocopy.core.jobs.model import OutputFileResult
from openaudiocopy.core.models.encoding import OutputPreset, validate_presets
from openaudiocopy.core.models.id3 import DEFAULT_ID3, Id3Settings
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.models.processing import PcmProcessing, ProcessingResult
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.encoding.plan import EncodingPlan


class MetadataPreference(StrEnum):
    EMBEDDED = "embedded"
    CUE = "cue"


@dataclass(frozen=True, slots=True)
class SplitOptions:
    mode: SplitMode
    naming: NamingSettings = NamingSettings()
    processing: PcmProcessing = PcmProcessing()
    encodings: tuple[OutputPreset, ...] = ()
    keep_wave: bool = False
    create_cue: bool = True
    metadata_preference: MetadataPreference = MetadataPreference.EMBEDDED
    private_report_paths: bool = True
    # How MP3 outputs are tagged.
    id3: Id3Settings = DEFAULT_ID3

    def __post_init__(self) -> None:
        if not isinstance(self.mode, SplitMode):
            raise ValueError("Unknown CUE splitting mode")
        if not isinstance(self.metadata_preference, MetadataPreference):
            raise ValueError("Unknown metadata preference")
        validate_presets(self.encodings)
        if any(
            type(value) is not bool
            for value in (self.keep_wave, self.create_cue, self.private_report_paths)
        ):
            raise ValueError("Split output options must be boolean")


@dataclass(frozen=True, slots=True)
class CueSource:
    name: str
    audio: FileSource


@dataclass(frozen=True, slots=True)
class SplitPlan:
    cue_path: Path
    cue_sha256: str
    document: CueDocument
    sources: tuple[CueSource, ...]
    layout: SplitLayout
    options: SplitOptions
    encoding: EncodingPlan
    warnings: tuple[str, ...]

    @property
    def directory(self) -> Path:
        return self.encoding.output_directory


@dataclass(frozen=True, slots=True)
class SplitProgress:
    stage: str
    filename: str = ""
    done: int = 0
    total: int = 0


@dataclass(frozen=True, slots=True)
class FileProcessing:
    filename: str
    source_digest: PcmDigest
    output_digest: PcmDigest
    processing: ProcessingResult


@dataclass(frozen=True, slots=True)
class SplitResult:
    status: str
    directory: Path
    outputs: tuple[OutputFileResult, ...] = ()
    processing: tuple[FileProcessing, ...] = ()
    encoding_tasks: tuple[str, ...] = ()
    error: str = ""
    cue_sheets: tuple[Path, ...] = ()
