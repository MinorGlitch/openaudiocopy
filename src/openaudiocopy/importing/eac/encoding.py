"""Translate recognized encoder semantics, discarding legacy command templates."""

import shlex

from openaudiocopy.core.models.encoding import (
    BitrateMode,
    FlacSettings,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.importing.model import ImportNote

from .profile_reader import WireField


def read_encoding_presets(
    fields: dict[str, WireField], used: set[str], notes: list[ImportNote]
) -> tuple[OutputPreset, ...] | None:
    presets = []
    for slot, suffix in enumerate(("", "2nd"), 1):
        kind = fields.get("ExternalEncoderType" + suffix)
        if kind is None:
            continue
        source_names = {
            name
            for name in fields
            if (
                name.startswith("ExternalEncod")
                or name.startswith("UseExternalEncoder")
            )
            and name.endswith("2nd") == bool(suffix)
        }
        used.update(source_names)
        try:

            def number(name: str, default: int = 0, suffix: str = suffix) -> int:
                field = fields.get(name + suffix)
                return field.integer() if field else default

            def text(name: str, suffix: str = suffix) -> str:
                field = fields.get(name + suffix)
                return field.string() if field else ""

            options = text("ExternalEncoderOptions").strip()
            if (
                kind.integer() == 20
                and text("ExternalEncoderExtension").lstrip(".").lower() == "flac"
            ):
                tokens = shlex.split(options)
                level = 5
                supported = {
                    "-V",
                    "--verify",
                    "%source%",
                    "%dest%",
                    "-o",
                    "--output-name=%dest%",
                }
                for token in tokens:
                    if token in {f"-{n}" for n in range(9)}:
                        level = int(token[1:])
                    elif token in ("--best", "--fast"):
                        level = 8 if token == "--best" else 0
                    elif token not in supported:
                        raise ValueError("Custom FLAC arguments require review")
                settings = FlacSettings(level)
            elif kind.integer() == 4 and not options:
                settings = Mp3Settings(
                    mode=BitrateMode.CBR, bitrate_kbps=number("ExternalEncodeRate", 192)
                )
                notes.append(
                    ImportNote(
                        "Output presets",
                        "LAME constant bitrate imported into the native MP3 preset.",
                    )
                )
            else:
                raise ValueError(
                    "Encoder scheme or arguments have no verified native mapping"
                )
            presets.append(
                OutputPreset(
                    identifier=f"imported-{slot}",
                    name=f"Imported encoder {slot}",
                    settings=settings,
                    enabled=bool(number("UseExternalEncoder")),
                    executable=text("ExternalEncoderProgram"),
                )
            )
            notes.append(
                ImportNote(
                    "Output presets",
                    "Review the executable path on this computer. "
                    "Legacy command text was discarded.",
                )
            )
        except (ValueError, UnicodeError) as error:
            notes.append(
                ImportNote(
                    "ExternalEncoderType" + suffix, str(error) + "; encoder omitted."
                )
            )
    return tuple(presets) if presets else None
