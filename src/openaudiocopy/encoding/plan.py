"""Encoding inputs independent of the device or file job that produced PCM."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.models.emphasis import EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.output import AudioFile, OutputLayout
from openaudiocopy.core.models.playlist import PlaylistSettings


@dataclass(frozen=True, slots=True)
class FileMetadata:
    filename: str
    tags: AudioTags
    emphasis: tuple[EmphasisRegion, ...] = ()


@dataclass(frozen=True, slots=True)
class EncodingPlan:
    output: OutputLayout
    encodings: tuple[OutputPreset, ...]
    metadata: tuple[FileMetadata, ...]
    output_directory: Path
    pcm_subdirectory: str = ".audio"
    private_report_paths: bool = True
    playlist: PlaylistSettings = PlaylistSettings()

    def tags_for(self, file: AudioFile) -> AudioTags:
        return next(
            item.tags for item in self.metadata if item.filename == file.filename
        )

    def emphasis_for(self, file: AudioFile) -> tuple[EmphasisRegion, ...]:
        return next(
            item.emphasis for item in self.metadata if item.filename == file.filename
        )
