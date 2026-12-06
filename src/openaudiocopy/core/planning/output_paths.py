"""Where each output set's files, logs, CUE sheets and playlists go.

OpenAudioCopy places its files as EAC 1.8 does. EAC builds the WAV file's path
from its base directory and main naming scheme, where a backslash creates
folders, and writes the primary encoder's file beside the WAV with the same
stem. Its secondary encoder has no folder
setting of its own: its "Additional Filename" scheme, which starts as a copy of
the main one, places its files under the same base directory. Each encoder's log
is written in the folder of its files; when both logs have one path, the second
report is appended to the first.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode

from .naming import component

# The manifest's name for the WAV output set.
WAVE_OUTPUT = "wav"


@dataclass(frozen=True, slots=True)
class OutputSet:
    """The WAV files or one output preset's files, and the folder they go in.

    The folder is relative to the extraction's base directory, the folder
    chosen for the output.
    """

    preset: OutputPreset | None
    folder: tuple[str, ...] = ()

    @property
    def identifier(self) -> str:
        if self.preset is None:
            return WAVE_OUTPUT
        return self.preset.identifier

    @property
    def label(self) -> str:
        if self.preset is None:
            return "the kept WAV files"
        return f"the output preset “{self.preset.name}”"

    def filename(self, filename: str) -> str:
        """The name of this set's file for one planned WAV file."""
        if self.preset is None:
            return filename
        return Path(filename).with_suffix(self.preset.extension).name

    def directory(self, root: Path) -> Path:
        return root.joinpath(*self.folder)

    def destination(self, root: Path, filename: str) -> Path:
        return self.directory(root) / self.filename(filename)

    def relative(self, filename: str) -> PurePosixPath:
        """A file of this set's folder, relative to the base directory."""
        return PurePosixPath(*self.folder, filename)


def plan_output_sets(
    presets: tuple[OutputPreset, ...],
    *,
    keep_wave: bool,
    album_folder: tuple[str, ...],
    render_folder: Callable[[str], tuple[str, ...]],
) -> tuple[OutputSet, ...]:
    """The WAV files when kept or when no preset is used, then every preset.

    The first preset's files lie beside the WAV files in the album folder, as
    EAC's primary encoder writes beside the WAV. An additional preset uses its
    own folder template, as EAC's secondary encoder uses its Additional
    Filename scheme, or the album folder when it has none.
    """
    sets = []
    if not presets or keep_wave:
        sets.append(OutputSet(None, album_folder))
    for index, preset in enumerate(presets):
        folder = album_folder
        if index > 0 and preset.folder is not None:
            folder = render_folder(preset.folder)
        sets.append(OutputSet(preset, folder))
    return tuple(sets)


def report_sets(sets: tuple[OutputSet, ...]) -> tuple[OutputSet, ...]:
    """The output sets a log reports on, the primary first.

    Every preset has a report. Kept WAV files belong to the primary preset's,
    as EAC's log covers its WAV and its primary encoder; WAV files are the
    primary output set only when no preset is used.
    """
    presets = tuple(item for item in sets if item.preset is not None)
    return presets or sets


def primary_set(sets: tuple[OutputSet, ...]) -> OutputSet:
    return report_sets(sets)[0]


def folder_sets(sets: tuple[OutputSet, ...]) -> tuple[OutputSet, ...]:
    """The first reported set of each folder.

    It alone writes that folder's CUE sheet and playlist. Every other set of the
    folder has its report appended to the same log.
    """
    folders: dict[tuple[str, ...], OutputSet] = {}
    for item in report_sets(sets):
        folders.setdefault(item.folder, item)
    return tuple(folders.values())


def preset_set(sets: tuple[OutputSet, ...], identifier: str) -> OutputSet:
    return next(
        item
        for item in sets
        if item.preset is not None and item.preset.identifier == identifier
    )


def log_destinations(
    sets: tuple[OutputSet, ...], root: Path, log_filename: str
) -> tuple[tuple[OutputSet, Path], ...]:
    """Each reported set and its log: one log per folder, under one name."""
    return tuple(
        (item, item.directory(root) / log_filename) for item in report_sets(sets)
    )


def base_directory(album_directory: Path, album_folder: tuple[str, ...]) -> Path:
    """The base directory of an album folder, wherever that folder now lies.

    A rip is written into a working copy of the base directory first, then
    moved; its output sets' folders are relative to whichever copy holds it.
    """
    if not album_folder:
        return album_directory
    if album_directory.parts[-len(album_folder) :] != album_folder:
        raise ValueError("The album folder does not match the extraction plan")
    return album_directory.parents[len(album_folder) - 1]


def playlist_filename(
    mode: OutputMode, first_filename: str, album_title: str, extension: str
) -> str:
    """A playlist is named after the album, or after a range's own file."""
    if mode == OutputMode.RANGE:
        return Path(first_filename).stem + extension
    return component(album_title or "Playlist") + extension


def refuse_collisions(
    files: Iterable[tuple[OutputSet, PurePosixPath]],
    primary: OutputSet,
) -> None:
    """Stop before any read when two output sets would write one path.

    EAC lets its secondary encoder overwrite the primary's file when both
    naming schemes produce the same path. OpenAudioCopy refuses that plan.
    Names are compared without case, as Windows and macOS folders do.
    """
    owners: dict[str, OutputSet] = {}
    for owner, path in files:
        key = str(path).casefold()
        earlier = owners.setdefault(key, owner)
        if earlier == owner:
            continue
        message = f"{earlier.label} and {owner.label} would both write “{path}”."
        message = message[0].upper() + message[1:]
        if owner == primary:
            # Only kept WAV files come before the primary preset.
            raise ValueError(
                message + " The first output preset already writes WAV files; "
                "turn off keeping WAV files in Compression Options."
            )
        assert owner.preset is not None
        raise ValueError(
            message + f" Give “{owner.preset.name}” its own folder template "
            "in Compression Options → Output Presets."
        )
