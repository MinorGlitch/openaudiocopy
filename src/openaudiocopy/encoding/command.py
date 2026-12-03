"""A user's own command-line encoder, run as EAC runs its external compressor.

OAC writes the audio to a temporary WAV file, runs the program with the
preset's arguments and takes the file it writes at %dest%. As in EAC, the
exit code is the only check: the file is not decoded. OAC adds no tags of its
own, except an ID3 tag on an MP3 file when "Add ID3 tag" is ticked. The queue
still publishes the file through its journal, so it appears whole or not at
all.
"""

import hashlib
import shlex
from collections.abc import Callable, Mapping
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.encoding.command_line import CommandValues, expand
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import CommandSettings, OutputPreset
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.outputs.wave import write_wave

from .adapter import EncoderIdentity
from .id3 import write_metadata
from .input import EncoderMetadata
from .model import EncodingRequest, EncodingStatus, PcmInput
from .process import EncoderError, ProcessResult, run_process

# The temporary WAV file the encoder reads, beside the file it writes.
SOURCE_NAME = ".encoder-input.wav"
# %lyricsfile%: UTF-8 text, where EAC writes the Windows code page.
LYRICS_NAME = ".encoder-lyrics.txt"
COVER_SUFFIXES = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif"}

# Placeholder values found in ordinary tags, for files that do not come
# from a CD extraction.
TAG_FIELDS = {
    "TITLE": "title",
    "ARTIST": "artist",
    "COMPOSER": "composer",
    "ALBUM": "albumtitle",
    "ALBUMARTIST": "albumartist",
    "GENRE": "genre",
    "COMMENT": "comment",
    "LYRICS": "lyrics",
    "DISCNUMBER": "cdnumber",
    "DISCTOTAL": "totalcds",
    "TRACKTOTAL": "numtracks",
}


def command_fields(request: EncodingRequest) -> tuple[tuple[str, str], ...]:
    """Placeholder values for one request: its tags, then the CD's own values."""
    fields: dict[str, str] = {}
    for name, value in request.tags.values:
        key = TAG_FIELDS.get(name.upper())
        if key is not None and key not in fields:
            fields[key] = value
        elif name.upper() == "DATE" and "year" not in fields:
            fields["year"] = value[:4]
        elif name.upper() == "TRACKNUMBER" and value.isdigit():
            number = int(value)
            fields.update(
                tracknr1=str(number),
                tracknr2=f"{number:02d}",
                tracknr3=f"{number:03d}",
            )
    fields.update(request.command_fields)
    if request.crc_comment and isinstance(request.source, PcmInput):
        fields["comment"] = f"CRC : {request.source.digest.crc32.upper()}"
    fields["original"] = str(request.destination)
    return tuple(fields.items())


def _settings(preset: OutputPreset) -> CommandSettings:
    if not isinstance(preset.settings, CommandSettings):
        raise EncoderError("A command-line encoder needs its command settings")
    return preset.settings


def resolve(preset: OutputPreset, cancel: CancellationToken) -> EncoderIdentity:
    _settings(preset)
    cancel.check()
    if not preset.executable:
        raise EncoderError("Unspecified encoder! Select the encoder program.")
    path = Path(preset.executable).expanduser()
    if not path.is_absolute():
        raise EncoderError("Select the encoder program with its full path")
    try:
        path = path.resolve(strict=True)
        with path.open("rb") as program:
            digest = hashlib.file_digest(program, "sha256").hexdigest()
    except OSError as error:
        raise EncoderError(f"Wrong path or program! {preset.executable}") from error
    if not path.is_file():
        raise EncoderError(f"Wrong path or program! {preset.executable}")
    return EncoderIdentity(path, path.name, digest, False)


def command_line(arguments: tuple[str, ...]) -> str:
    """The command as one line, for logs and messages."""
    return shlex.join(arguments)


def run(
    preset: OutputPreset,
    identity: EncoderIdentity,
    source: Path,
    destination: Path,
    fields: Mapping[str, str],
    cover: Path | None,
    cancel: CancellationToken,
    lyrics: Path | None = None,
) -> tuple[tuple[str, ...], ProcessResult]:
    """Run the encoder once; the command line and what the program returned."""
    settings = _settings(preset)
    values = dict(fields)
    original = values.pop("original", str(destination))
    values["bitrate"] = str(settings.bitrate_kbps)
    values["coverfile"] = str(cover) if cover is not None else ""
    values["lyricsfile"] = str(lyrics) if lyrics is not None else ""
    arguments = (
        str(identity.executable),
        *expand(
            settings.arguments,
            CommandValues(
                source=str(source),
                destination=str(destination),
                original=original,
                fields=values,
                high_quality=settings.high_quality,
                crc=settings.crc,
                lyrics=lyrics is not None,
                cover=cover is not None,
            ),
        ),
    )
    try:
        result = run_process(
            arguments,
            cancel,
            cwd=destination.parent,
            check_exit_code=settings.check_exit_code,
        )
    except EncoderError as error:
        raise EncoderError(
            f"{error}\n\nCommand line: {command_line(arguments)}"
        ) from error
    return arguments, result


def encode(
    source: Path,
    destination: Path,
    expected: PcmDigest,
    tags: EncoderMetadata,
    preset: OutputPreset,
    identity: EncoderIdentity,
    cancel: CancellationToken,
    progress: Callable[[str, int], None],
) -> CodecValidation | None:
    if resolve(preset, cancel) != identity:
        raise EncoderError("The encoder program changed after it was checked")
    work = destination.parent
    wave = work / SOURCE_NAME
    write_wave(
        source,
        wave,
        expected,
        cancel,
        lambda n: progress(EncodingStatus.ENCODING, n),
    )

    fields = dict(tags.command_fields)
    fields["trackcrc"] = expected.crc32.upper()

    # The cover and lyrics are given to the encoder as files beside the WAV.
    cover = None
    if tags.pictures:
        picture = tags.pictures[0]
        cover = work / (
            ".encoder-cover" + COVER_SUFFIXES.get(picture.info.media_type, ".img")
        )
        cover.write_bytes(picture.data)
    lyrics = None
    if fields.get("lyrics"):
        lyrics = work / LYRICS_NAME
        lyrics.write_text(fields["lyrics"], encoding="utf-8")
    try:
        arguments, _result = run(
            preset, identity, wave, destination, fields, cover, cancel, lyrics
        )
    finally:
        for extra in (cover, lyrics):
            if extra is not None:
                extra.unlink(missing_ok=True)
    if not destination.is_file() or destination.stat().st_size == 0:
        raise EncoderError(
            "The encoder wrote no file at %dest%.\n\n"
            f"Command line: {command_line(arguments)}"
        )
    wave.unlink()
    if preset.write_tags:
        # EAC's "Add ID3 tag": the tag is put before the encoder's file.
        write_metadata(destination, tags, frames=expected.frames)
    progress(EncodingStatus.ENCODING, expected.frames)
    # Trusted on its exit code, as in EAC: nothing was decoded to check it.
    return None


def verify(
    path: Path,
    expected: PcmDigest,
    tags: EncoderMetadata,
    preset: OutputPreset,
    cancel: CancellationToken,
    progress: Callable[[int], None],
) -> CodecValidation | None:
    return None


class CommandAdapter:
    @staticmethod
    def audio_options(preset: OutputPreset) -> tuple[str, ...]:
        return (_settings(preset).arguments,)

    @staticmethod
    def validate_metadata(metadata: EncoderMetadata) -> None:
        # Tags reach the file only through the command line's placeholders.
        return None

    resolve = staticmethod(resolve)
    encode = staticmethod(encode)
    verify = staticmethod(verify)
