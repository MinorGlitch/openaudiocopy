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
        return directory / (Path(filename).stem + suffix + "." + preset.codec)

    return (
        directory / preset.identifier / Path(filename).with_suffix("." + preset.codec)
    )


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
