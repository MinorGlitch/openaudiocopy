"""Shared output destinations for encoding and reporting planned files."""

from pathlib import Path

from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode


def encoded_destination(
    directory: Path,
    filename: str,
    mode: OutputMode,
    preset: OutputPreset,
    first_preset: OutputPreset,
) -> Path:
    if mode == OutputMode.RANGE:
        suffix = "" if preset == first_preset else f" - {preset.identifier}"
        return directory / (Path(filename).stem + suffix + preset.extension)

    return directory / preset.identifier / Path(filename).with_suffix(preset.extension)


def album_log_preset(
    presets: tuple[OutputPreset, ...], *, keep_wave: bool
) -> OutputPreset | None:
    """The output set the album log describes: the WAV files or the first preset."""
    if not presets or keep_wave:
        return None
    return presets[0]


def preset_log_presets(
    presets: tuple[OutputPreset, ...], *, keep_wave: bool
) -> tuple[OutputPreset, ...]:
    """Presets with a log of their own, as EAC logs its secondary encoder."""
    if keep_wave:
        return presets
    return presets[1:]


def preset_log_destination(
    directory: Path, log_filename: str, mode: OutputMode, preset: OutputPreset
) -> Path:
    """A preset's log lies beside its files, under the album log's name."""
    if mode == OutputMode.RANGE:
        return directory / f"{Path(log_filename).stem} - {preset.identifier}.log"
    return directory / preset.identifier / log_filename


def output_destinations(
    directory: Path,
    filename: str,
    mode: OutputMode,
    presets: tuple[OutputPreset, ...] = (),
    *,
    keep_wave: bool = False,
) -> tuple[Path, ...]:
    paths = []
    if not presets or keep_wave:
        paths.append(directory / filename)
    paths.extend(
        encoded_destination(directory, filename, mode, preset, presets[0])
        for preset in presets
    )
    return tuple(paths)
