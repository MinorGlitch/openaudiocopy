"""Translate recognized encoder semantics, discarding legacy command templates."""

import shlex

from openaudiocopy.core.models.encoding import (
    BitrateMode,
    FlacSettings,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.importing.model import ImportNote

from .naming import split_naming_scheme
from .profile_reader import WireField

# EAC's "Additional Filename" scheme for the secondary encoder, and its
# switches. It has no folder setting of its own: the scheme's folders lie
# below the same base directory as the main scheme's.
ADDITIONAL_NAMING = (
    "FileNamingConvention2nd",
    "VariousFileNamingConvention2nd",
    "UseVariousFileNamingConvention2nd",
    "FileNameReplaceSpaces2nd",
)


def _additional_folder(
    fields: dict[str, WireField], used: set[str], notes: list[ImportNote]
) -> str | None:
    """The secondary encoder's folder template, or None for the album folder.

    Only the scheme's folders are imported. Every preset names its files with
    the main scheme, its spaces replaced as the main scheme's are.
    """
    used.update(name for name in ADDITIONAL_NAMING if name in fields)
    for name in ADDITIONAL_NAMING[1:]:
        main = fields.get(name.removesuffix("2nd"))
        if name in fields and (main is None or main.data != fields[name].data):
            notes.append(
                ImportNote(
                    name,
                    "Additional presets use the main various-artists and "
                    "space settings; this differing value is omitted.",
                )
            )

    source = "FileNamingConvention2nd"
    if source not in fields:
        return None
    try:
        folder, filename = split_naming_scheme(fields[source].string())
        main_folder, main_filename = "", ""
        if "FileNamingConvention" in fields:
            main_scheme = fields["FileNamingConvention"].string()
            main_folder, main_filename = split_naming_scheme(main_scheme)
    except (ValueError, UnicodeError) as error:
        notes.append(ImportNote(source, f"Additional folder omitted: {error}"))
        return None

    if filename != main_filename:
        notes.append(
            ImportNote(
                source,
                "Only the folders were imported; the additional encoder's files "
                "are named with the main naming scheme.",
            )
        )
    # EAC's additional scheme starts as a copy of the main one. A preset that
    # still follows it writes in the album folder.
    if folder == main_folder:
        return None
    return folder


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
            folder = None
            if suffix:
                folder = _additional_folder(fields, used, notes)
            presets.append(
                OutputPreset(
                    identifier=f"imported-{slot}",
                    name=f"Imported encoder {slot}",
                    settings=settings,
                    enabled=bool(number("UseExternalEncoder")),
                    executable=text("ExternalEncoderProgram"),
                    folder=folder,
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
