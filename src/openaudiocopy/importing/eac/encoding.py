"""Translate EAC's external encoders into native or command-line presets."""

import shlex
from collections.abc import Callable

from openaudiocopy.core.encoding.command_line import convert_legacy
from openaudiocopy.core.encoding.command_templates import template_for
from openaudiocopy.core.models.encoding import (
    BitrateMode,
    CommandSettings,
    FlacSettings,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.importing.model import ImportNote, NoteKind

from .naming import split_naming_scheme
from .profile_reader import WireField

# EAC's "Additional Filename" scheme for the secondary encoder, and its
# switches. It has no folder setting of its own: the scheme's folders lie
# below the same base directory as the main scheme's.
# EAC's parameter passing schemes that have a current encoder template.
USER_DEFINED_SCHEME = 20
SCHEME_TEMPLATES = {4: "lame", 7: "oggenc", 16: "mac"}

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
                kind=NoteKind.CHANGED,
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
            level = _flac_level(options)
            if (
                kind.integer() == USER_DEFINED_SCHEME
                and text("ExternalEncoderExtension").lstrip(".").lower() == "flac"
                and level is not None
            ):
                settings = FlacSettings(level)
            elif kind.integer() == 4 and not options:
                settings = Mp3Settings(
                    mode=BitrateMode.CBR, bitrate_kbps=number("ExternalEncodeRate", 192)
                )
                notes.append(
                    ImportNote(
                        "Output presets",
                        "LAME constant bitrate imported into the native MP3 preset.",
                        kind=NoteKind.CHANGED,
                    )
                )
            else:
                settings = _command_settings(
                    kind.integer(), options, number, text, suffix, notes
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
                    write_tags=not isinstance(settings, CommandSettings),
                )
            )
            notes.append(
                ImportNote(
                    "Output presets",
                    "Review the encoder program's path on this computer.",
                    kind=NoteKind.REVIEW,
                )
            )
        except (ValueError, UnicodeError) as error:
            notes.append(
                ImportNote(
                    "ExternalEncoderType" + suffix, str(error) + "; encoder omitted."
                )
            )
    return tuple(presets) if presets else None


def _flac_level(options: str) -> int | None:
    """The compression level of a plain FLAC command line, or None.

    Only a command line the native FLAC preset reproduces exactly is mapped
    to it; any other stays a command-line encoder.
    """
    level = 5
    supported = {
        "-V",
        "--verify",
        "%source%",
        "%dest%",
        "-o",
        "--output-name=%dest%",
    }
    try:
        tokens = shlex.split(options)
    except ValueError:
        return None
    for token in tokens:
        if token in {f"-{n}" for n in range(9)}:
            level = int(token[1:])
        elif token in ("--best", "--fast"):
            level = 8 if token == "--best" else 0
        elif token not in supported:
            return None
    return level


def _command_settings(
    scheme: int,
    options: str,
    number: Callable[..., int],
    text: Callable[[str], str],
    suffix: str,
    notes: list[ImportNote],
) -> CommandSettings:
    """EAC's encoder as a command-line preset, keeping its own command line.

    EAC builds the command line of a named scheme itself. For the schemes
    with a current encoder, OAC's template takes its place.
    """
    source = "ExternalEncoderType" + suffix
    bitrate = number("ExternalEncodeRate", 192)
    if not 8 <= bitrate <= 1411:
        bitrate = 192
    switches = dict(
        bitrate_kbps=bitrate,
        high_quality=bool(number("ExternalEncoderHQ", 1)),
        crc=bool(number("ExternalEncoderCreateCRC")),
        check_exit_code=bool(number("ExternalEncoderCheckReturnCode", 1)),
    )
    if number("ExternalEncoderID3Tag"):
        notes.append(
            ImportNote(
                "ExternalEncoderID3Tag" + suffix,
                "EAC added an ID3 tag after compression; OpenAudioCopy passes "
                "tags only through the command line.",
            )
        )
    if scheme == USER_DEFINED_SCHEME:
        extension = text("ExternalEncoderExtension").strip().lstrip(".")
        return CommandSettings(
            scheme="user",
            extension=extension,
            arguments=convert_legacy(options),
            **switches,
        )
    key = SCHEME_TEMPLATES.get(scheme)
    if key is None:
        raise ValueError(
            "This EAC encoder scheme has no current encoder; add a "
            "command-line encoder for it"
        )
    template = template_for(key)
    notes.append(
        ImportNote(
            source,
            f"EAC's own command line for {template.name} was replaced with "
            "OpenAudioCopy's template; review its options.",
            kind=NoteKind.REVIEW,
        )
    )
    return CommandSettings(
        scheme=template.key,
        extension=template.extension,
        arguments=template.arguments,
        **switches,
    )
