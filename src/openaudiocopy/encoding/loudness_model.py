"""Durable measurements of an encoded file awaiting final tags and publication."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.loudness.model import Loudness


@dataclass(frozen=True, slots=True)
class OutputLoudness:
    staged: Path
    sha256: str
    track: Loudness
    album: Loudness | None = None
    tagged: Path | None = None
    tagged_sha256: str = ""
