"""Measured output validation, separate from optical read verification."""

from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.pcm.checksums import PcmDigest


class ValidationKind(StrEnum):
    IDENTICAL_PCM = "Identical PCM"
    LOSSY_AUDIO = "Lossy audio validated"


@dataclass(frozen=True, slots=True)
class CodecValidation:
    kind: ValidationKind
    source_frames: int
    decoded: PcmDigest
    encoder_delay: int = 0
    encoder_padding: int = 0
    encoded_sample_rate: int = 44100
    encoded_frames: int | None = None
    deemphasis_applied: bool = False
