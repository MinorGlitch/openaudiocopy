"""Encoding inputs independent of the device or file job that produced PCM."""

from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.models.emphasis import EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.id3 import DEFAULT_ID3, Id3Settings
from openaudiocopy.core.models.output import AudioFile, OutputLayout
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.planning.output_paths import OutputSet, primary_set


@dataclass(frozen=True, slots=True)
class FileMetadata:
    filename: str
    tags: AudioTags
    emphasis: tuple[EmphasisRegion, ...] = ()
    # Values for a command-line encoder's placeholders, by placeholder name.
    command_fields: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class EncodingPlan:
    output: OutputLayout
    # The WAV files when written, then each preset's, with folders relative
    # to the destination.
    output_sets: tuple[OutputSet, ...]
    metadata: tuple[FileMetadata, ...]
    destination: Path
    pcm_subdirectory: str = ".audio"
    private_report_paths: bool = True
    playlist: PlaylistSettings = PlaylistSettings()
    # How MP3 files are tagged; whether each file's comment is its CRC; the
    # disc's table of contents and the encoder credit for ID3 tags.
    id3: Id3Settings = DEFAULT_ID3
    crc_comment: bool = False
    disc_toc: bytes = b""
    encoder_credit: str = ""

    @property
    def encodings(self) -> tuple[OutputPreset, ...]:
        return tuple(item.preset for item in self.output_sets if item.preset)

    @property
    def output_directory(self) -> Path:
        """The folder of the primary output set, where WAV files are written."""
        return primary_set(self.output_sets).directory(self.destination)

    def tags_for(self, file: AudioFile) -> AudioTags:
        return next(
            item.tags for item in self.metadata if item.filename == file.filename
        )

    def command_fields_for(self, file: AudioFile) -> tuple[tuple[str, str], ...]:
        return next(
            item.command_fields
            for item in self.metadata
            if item.filename == file.filename
        )

    def emphasis_for(self, file: AudioFile) -> tuple[EmphasisRegion, ...]:
        return next(
            item.emphasis for item in self.metadata if item.filename == file.filename
        )
