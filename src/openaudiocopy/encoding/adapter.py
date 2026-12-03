"""Codec boundary used by the queue; adapters never own task or file lifetimes."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    CommandSettings,
    FlacSettings,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
    WaveSettings,
)
from openaudiocopy.core.pcm.checksums import PcmDigest

from .input import EncoderMetadata
from .process import EncoderError


@dataclass(frozen=True, slots=True)
class EncoderIdentity:
    executable: Path
    version: str
    sha256: str
    bundled: bool


class CodecAdapter(Protocol):
    def audio_options(self, preset: OutputPreset) -> tuple[str, ...]: ...

    def validate_metadata(self, metadata: EncoderMetadata) -> None: ...

    def resolve(
        self, preset: OutputPreset, cancel: CancellationToken
    ) -> EncoderIdentity: ...

    def encode(
        self,
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> CodecValidation | None: ...

    def verify(
        self,
        path: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        cancel: CancellationToken,
        progress: Callable[[int], None],
    ) -> CodecValidation | None: ...


def adapter_for(preset: OutputPreset) -> CodecAdapter:
    if isinstance(preset.settings, WaveSettings):
        from .wave import WaveAdapter

        return WaveAdapter()
    if isinstance(preset.settings, FlacSettings):
        from .flac import FlacAdapter

        return FlacAdapter()
    if isinstance(preset.settings, Mp3Settings):
        from .mp3 import Mp3Adapter

        return Mp3Adapter()
    if isinstance(preset.settings, AlacSettings):
        from .alac import AlacAdapter

        return AlacAdapter()
    if isinstance(preset.settings, OpusSettings):
        from .opus import OpusAdapter

        return OpusAdapter()
    if isinstance(preset.settings, CommandSettings):
        from .command import CommandAdapter

        return CommandAdapter()
    raise EncoderError(f"Unsupported output codec: {preset.codec}")
