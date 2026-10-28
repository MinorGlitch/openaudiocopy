"""Immutable encoding requests and observable task state."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.output import CueSheet
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.pcm.checksums import PcmDigest

from .adapter import EncoderIdentity


class EncodingStatus(StrEnum):
    QUEUED = "Queued"
    ENCODING = "Encoding"
    DECODING = "Decoding input"
    CHECKING = "Checking decoded PCM"
    COMPLETE = "Complete"
    FAILED = "Failed"
    CANCELLED = "Cancelled"
    INTERRUPTED = "Interrupted"
    UNAVAILABLE = "Source unavailable"
    ENCODER_CHANGED = "Encoder changed"


TERMINAL = set(EncodingStatus) - {
    EncodingStatus.QUEUED,
    EncodingStatus.ENCODING,
    EncodingStatus.DECODING,
    EncodingStatus.CHECKING,
}


@dataclass(frozen=True, slots=True)
class PcmArtifact:
    path: Path
    digest: PcmDigest
    processing: ProcessingResult | None = None


@dataclass(frozen=True, slots=True)
class AudioFileInput:
    """Validated user input. The queue never owns or deletes this file."""

    path: Path
    digest: PcmDigest
    identity: tuple[int, int, int, int]
    sha256: str

    @property
    def processing(self) -> None:
        return None


@dataclass(frozen=True, slots=True)
class OutputLocation:
    path: Path
    device: int
    inode: int


@dataclass(frozen=True, slots=True)
class EncodingRequest:
    artifact: PcmArtifact | AudioFileInput
    destination: Path
    preset: OutputPreset
    identity: EncoderIdentity
    tags: AudioTags
    track_numbers: tuple[int, ...]
    companions: tuple[CueSheet, ...] = ()
    source_filename: str | None = None
    report_directory: Path | None = None
    private_report_paths: bool = True
    batch_id: str | None = None
    output_location: OutputLocation | None = None
    metadata_warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EncodingSnapshot:
    identifier: str
    request: EncodingRequest
    status: EncodingStatus = EncodingStatus.QUEUED
    done_frames: int = 0
    error: str = ""
    attempts: int = 1
    in_extraction: bool = False
    validation: CodecValidation | None = None
