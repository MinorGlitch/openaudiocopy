"""Frozen file-conversion choices, previews and results."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.models.encoding import OutputPreset, WaveSettings
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.encoding.model import EncodingRequest, EncodingSnapshot

WAVE_OUTPUT = OutputPreset(
    identifier="wav",
    name="WAV",
    settings=WaveSettings(),
    write_tags=False,
    embed_cover=False,
)


@dataclass(frozen=True, slots=True)
class ConversionOptions:
    presets: tuple[OutputPreset, ...] = (OutputPreset(),)
    naming: NamingSettings | None = None
    private_report_paths: bool = True


@dataclass(frozen=True, slots=True)
class ConversionPlan:
    identifier: str
    directory: Path
    requests: tuple[EncodingRequest, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ConversionProgress:
    stage: str
    filename: str = ""
    done: int = 0
    total: int = 0


@dataclass(frozen=True, slots=True)
class ConversionResult:
    status: str
    directory: Path
    tasks: tuple[EncodingSnapshot, ...]
    error: str = ""
