"""CFG conversion for native output presets, without legacy command templates."""

from collections.abc import Mapping
from dataclasses import asdict
from typing import cast

from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    BitrateMode,
    FlacSettings,
    Mp3Settings,
    OpusMode,
    OpusSettings,
    OutputPreset,
    WaveSettings,
)


def preset_values(preset: OutputPreset) -> dict[str, object]:
    result: dict[str, object] = dict(asdict(preset))
    result.pop("settings")
    result.update(asdict(preset.settings))
    result["codec"] = preset.codec
    return result


def read_preset(values: Mapping[str, object]) -> OutputPreset:
    data = dict(values)
    codec = data.pop("codec", None)
    try:
        if codec == "wav":
            settings = WaveSettings()
        elif codec == "flac":
            settings = FlacSettings(compression=cast(int, data.pop("compression")))
        elif codec == "mp3":
            settings = Mp3Settings(
                mode=BitrateMode(data.pop("mode")),
                bitrate_kbps=cast(int, data.pop("bitrate_kbps")),
                vbr_quality=cast(int, data.pop("vbr_quality")),
            )
        elif codec == "alac":
            settings = AlacSettings()
        elif codec == "opus":
            settings = OpusSettings(
                mode=OpusMode(data.pop("mode")),
                bitrate_kbps=cast(int, data.pop("bitrate_kbps")),
                complexity=cast(int, data.pop("complexity")),
            )
        else:
            raise ValueError("Unknown output codec")
        allowed = {
            "identifier",
            "name",
            "enabled",
            "executable",
            "write_tags",
            "embed_cover",
            "replay_gain",
            "deemphasis",
        }
        # A preset saved before presets had folder templates has none, and
        # writes in the album folder.
        folder = cast(str | None, data.pop("folder", None))
        if set(data) != allowed:
            raise ValueError("Output preset does not match the current schema")
        return OutputPreset(
            identifier=cast(str, data["identifier"]),
            name=cast(str, data["name"]),
            settings=settings,
            enabled=cast(bool, data["enabled"]),
            executable=cast(str, data["executable"]),
            write_tags=cast(bool, data["write_tags"]),
            embed_cover=cast(bool, data["embed_cover"]),
            replay_gain=GainMode(data["replay_gain"]),
            deemphasis=cast(bool, data["deemphasis"]),
            folder=folder,
        )
    except (TypeError, KeyError) as error:
        raise ValueError("Invalid output preset") from error
