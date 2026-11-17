"""Recording format, settings and measured state."""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from openaudiocopy.core.models.pcm import CD_PCM, PcmFormat


class RecordingState(StrEnum):
    READY = "Ready"
    LISTENING = "Listening"
    RECORDING = "Recording"
    PAUSED = "Paused"
    FINISHING = "Saving"
    COMPLETE = "Saved"
    FAILED = "Interrupted"
    DISCARDED = "Discarded"


@dataclass(frozen=True, slots=True)
class InputDevice:
    identifier: str
    name: str
    formats: tuple[PcmFormat, ...]


@dataclass(frozen=True, slots=True)
class RecordingSettings:
    destination: Path
    format: PcmFormat = CD_PCM
    history_seconds: int = 0

    def __post_init__(self) -> None:
        if self.format.channels not in (1, 2):
            raise ValueError("Recording supports mono or stereo")
        if self.format.bits_per_sample not in (16, 32):
            raise ValueError("Recording supports signed 16- or 32-bit PCM")
        if not 8000 <= self.format.sample_rate <= 192000:
            raise ValueError("Unsupported recording sample rate")
        if (
            type(self.history_seconds) is not int
            or not 0 <= self.history_seconds <= 600
        ):
            raise ValueError("History must be between 0 and 600 seconds")
        if self.history_bytes > 64 * 1024 * 1024:
            raise ValueError("Choose a shorter history; its limit is 64 MiB")
        if self.destination.suffix.lower() != ".wav":
            raise ValueError("Choose a WAV filename")

    @property
    def history_bytes(self) -> int:
        return self.history_seconds * self.format.sample_rate * self.format.frame_bytes


@dataclass(frozen=True, slots=True)
class RecordingStatus:
    state: RecordingState = RecordingState.READY
    frames: int = 0
    history_frames: int = 0
    received_frames: int = 0
    path: Path | None = None
    error: str = ""


class PcmInput(Protocol):
    """Methods belong to the capture thread. Empty read means no input yet."""

    def open(self, identifier: str, format: PcmFormat) -> None: ...
    def available_bytes(self) -> int: ...
    def read(self, maximum: int) -> bytes: ...
    def close(self) -> None: ...
