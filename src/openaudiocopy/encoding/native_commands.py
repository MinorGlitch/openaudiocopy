"""What a bundled encoder runs, shown to the user, and its copy as a command.

The preview is built by the same function the encoder uses, with %source%
and %dest% in place of the working files, so it cannot drift from what runs.
"""

from dataclasses import replace
from uuid import uuid4

from openaudiocopy.core.encoding.command_templates import CODEC_TEMPLATES, template_for
from openaudiocopy.core.encoding.extra_options import split_options
from openaudiocopy.core.models.encoding import CommandSettings, OutputPreset

from .alac import AlacAdapter
from .flac import FlacAdapter
from .mp3 import Mp3Adapter
from .opus import OpusAdapter

ADAPTERS = {
    "flac": FlacAdapter,
    "mp3": Mp3Adapter,
    "alac": AlacAdapter,
    "opus": OpusAdapter,
}
BUNDLED_NAMES = {"flac": "flac", "mp3": "lame", "alac": "refalac", "opus": "opusenc"}
# The FLAC preview's stand-in for the tag and artwork files OAC writes.
FLAC_TAGS = ("--tag-from-file=NAME=<file>…", "--picture=<file>…")


def bundled_program(codec: str) -> str:
    """The path of the encoder program that ships with OpenAudioCopy."""
    if codec == "flac":
        from openaudiocopy_flac import executable

        return str(executable())
    if codec == "mp3":
        from openaudiocopy_mp3 import encoder

        return str(encoder())
    if codec == "alac":
        from openaudiocopy_alac import executable

        return str(executable())
    from openaudiocopy_opus import encoder

    return str(encoder())


def command_preview(preset: OutputPreset) -> tuple[str, ...] | None:
    """The bundled encoder's command line, or None for WAV and commands."""
    adapter = ADAPTERS.get(preset.codec)
    if adapter is None:
        return None
    # A bundled program is shown by its name, which needs no installed copy.
    program = preset.executable or BUNDLED_NAMES[preset.codec]
    tags = FLAC_TAGS if preset.codec == "flac" and preset.write_tags else ()
    return adapter.command(preset, program, "%source%", "%dest%", tags)


def as_command_preset(preset: OutputPreset) -> OutputPreset:
    """The preset as a command-line encoder, with its program and options.

    The copy reads a WAV file, as every command-line encoder does, so OAC's
    raw input options are left out, and the encoder template supplies the
    tags through placeholders. Its files are no longer decoded and checked.
    """
    adapter = ADAPTERS.get(preset.codec)
    if adapter is None:
        raise ValueError("Only a bundled encoder's preset can be copied")
    template = template_for(CODEC_TEMPLATES[preset.codec])
    options = [*adapter.encoding_options(preset), *split_options(preset.extra_options)]
    arguments = " ".join(
        part
        for part in (
            " ".join(_quoted(option) for option in options),
            template.tags,
            template.files,
        )
        if part
    )
    return replace(
        preset,
        identifier="command-" + uuid4().hex[:8],
        name=f"{preset.name} (command line)"[:128],
        executable=preset.executable or bundled_program(preset.codec),
        settings=CommandSettings(
            scheme=template.key,
            extension=template.extension,
            arguments=arguments,
        ),
        write_tags=False,
        extra_options="",
    )


def _quoted(argument: str) -> str:
    if argument and not any(c.isspace() or c == '"' for c in argument):
        return argument
    return '"' + argument.replace('"', "") + '"'
