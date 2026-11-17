"""Metadata for prefix-based files and containers that must rewrite their tables."""

from dataclasses import dataclass

from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.tagging.model import TagEdit

MAX_METADATA_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class PrefixTags:
    prefix: bytes
    audio_start: int
    tags: AudioTags
    duration: float
    warnings: tuple[str, ...] = ()

    @property
    def byte_count(self) -> int:
        return len(self.prefix)


@dataclass(frozen=True, slots=True)
class PrefixUpdate:
    prefix: bytes
    tags: AudioTags
    warnings: tuple[str, ...] = ()

    @property
    def byte_count(self) -> int:
        return len(self.prefix)


@dataclass(frozen=True, slots=True)
class ContainerTags:
    tags: AudioTags
    duration: float
    byte_count: int
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ContainerUpdate:
    edit: TagEdit
    tags: AudioTags
    byte_count: int
    warnings: tuple[str, ...] = ()


type FileTags = PrefixTags | ContainerTags
type PreparedTags = PrefixUpdate | ContainerUpdate


def metadata_changed(original: FileTags, prepared: PreparedTags) -> bool:
    if isinstance(original, PrefixTags) and isinstance(prepared, PrefixUpdate):
        return original.prefix != prepared.prefix
    if isinstance(original, ContainerTags) and isinstance(prepared, ContainerUpdate):
        return not prepared.edit.empty
    raise ValueError("The metadata update does not match the file container")
