"""CFG conversion for native output presets, without legacy command templates."""

from collections.abc import Mapping
from dataclasses import asdict
from typing import cast

from openaudiocopy.core.models.encoding import (
    BitrateMode,
    FlacSettings,
    Mp3Settings,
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
            settings = FlacSettings(compression=cast(int, data.pop("compression", 5)))
        elif codec == "mp3":
            settings = Mp3Settings(
                mode=BitrateMode(data.pop("mode", "vbr")),
                bitrate_kbps=cast(int, data.pop("bitrate_kbps", 192)),
                vbr_quality=cast(int, data.pop("vbr_quality", 2)),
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
        }
        if set(data) - allowed:
            raise ValueError("Unknown output preset field")
        return OutputPreset(
            identifier=cast(str, data["identifier"]),
            name=cast(str, data["name"]),
            settings=settings,
            enabled=cast(bool, data.get("enabled", True)),
            executable=cast(str, data.get("executable", "")),
            write_tags=cast(bool, data.get("write_tags", codec != "wav")),
            embed_cover=cast(bool, data.get("embed_cover", codec != "wav")),
        )
    except (TypeError, KeyError) as error:
        raise ValueError("Invalid output preset") from error
