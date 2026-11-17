from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.audiofiles.tagging.model import FileTags, PreparedTags


@dataclass(frozen=True, slots=True)
class TaggedFile:
    path: Path
    sha256: str
    metadata: FileTags


@dataclass(frozen=True, slots=True)
class FileChange:
    original: TaggedFile
    destination: Path
    prepared: PreparedTags


@dataclass(frozen=True, slots=True)
class CueChange:
    path: Path
    sha256: str
    data: bytes


@dataclass(frozen=True, slots=True)
class TagPlan:
    files: tuple[FileChange, ...]
    cues: tuple[CueChange, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FileResult:
    source: Path
    destination: Path
    status: str


@dataclass(frozen=True, slots=True)
class TagResult:
    files: tuple[FileResult, ...]
    status: str
    error: str = ""
    cleanup_warning: str = ""
