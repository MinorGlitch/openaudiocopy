"""Reference FLAC adapter. The queue owns lifecycle and publication."""

import hashlib
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.audiofiles.vorbis import validate_comment_name
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.encoding.extra_options import check_extra_options
from openaudiocopy.core.models.codec import CodecValidation, ValidationKind
from openaudiocopy.core.models.encoding import FlacSettings, OutputPreset
from openaudiocopy.core.models.pcm import CD_PCM
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest

from .adapter import EncoderIdentity
from .input import EncoderMetadata
from .metadata import read_metadata
from .process import EncoderError, run_process


def resolve_encoder(preset: OutputPreset, cancel: CancellationToken) -> EncoderIdentity:
    if not isinstance(preset.settings, FlacSettings):
        raise EncoderError(f"{preset.codec.upper()} encoding is not connected yet")
    if preset.executable:
        path = Path(preset.executable).expanduser()
        if not path.is_absolute():
            raise EncoderError("Select an absolute encoder executable path")
        path = path.resolve(strict=True)
    else:
        from openaudiocopy_flac import executable

        path = executable().resolve(strict=True)
    result = run_process((str(path), "--version"), cancel, timeout=10)
    version = result.stdout.decode("ascii", errors="replace").strip()
    if not re.fullmatch(r"flac 1\.(?:[4-9]|[1-9]\d+)\.\d+(?:\S*)?", version):
        raise EncoderError("Select the reference FLAC encoder, version 1.4 or newer")
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    return EncoderIdentity(path, version, digest, not bool(preset.executable))


def validate_metadata(metadata: EncoderMetadata) -> None:
    for key, _ in metadata.values:
        validate_comment_name(key)
        if "~" in key:
            # The CLI still enforces Vorbis's older U+007D upper bound.
            raise EncoderError("This FLAC encoder cannot write '~' in comment names")
    for picture in metadata.pictures:
        if "|" in picture.description:
            raise EncoderError(
                "FLAC artwork descriptions cannot contain '|' with this encoder"
            )
        block_size = (
            32
            + len(picture.info.media_type.encode("ascii"))
            + len(picture.data)
            + len(picture.description.encode("utf-8"))
        )
        if block_size >= 1 << 24:
            raise EncoderError("Cover artwork exceeds the FLAC picture block limit")


def _tag_arguments(tags: EncoderMetadata, directory: Path) -> list[str]:
    arguments = ["--no-utf8-convert"]
    for index, (key, text) in enumerate(tags.values):
        path = directory / f"tag-{index}.txt"
        path.write_bytes(text.encode("utf-8"))
        arguments.append(f"--tag-from-file={key}={path}")
    for index, picture in enumerate(tags.pictures):
        info = picture.info
        path = directory / f"picture-{index}"
        path.write_bytes(picture.data)
        resolution = f"{info.width}x{info.height}x{info.depth}/{info.colors}"
        arguments.append(
            f"--picture={picture.role}|{info.media_type}|{picture.description}|{resolution}|{path}"
        )
    return arguments


def verify_flac(
    path: Path,
    expected: PcmDigest,
    tags: EncoderMetadata,
    preset: OutputPreset,
    cancel: CancellationToken,
    progress: Callable[[int], None],
) -> CodecValidation:
    metadata = read_metadata(path)
    if metadata.format != CD_PCM:
        raise EncoderError(
            "FLAC output changed the PCM format: "
            f"expected {CD_PCM.description}; got {metadata.format.description}"
        )
    wanted_tags = tuple((key.upper(), value) for key, value in tags.values)
    if metadata.frames != expected.frames or Counter(metadata.tags) != Counter(
        wanted_tags
    ):
        raise EncoderError("FLAC sample count or tags differ from the encoding plan")
    if metadata.artwork != tags.pictures:
        raise EncoderError("FLAC artwork differs from the encoding plan")
    digest = PcmChecksums()
    remaining = bytearray()
    consumed = 0

    def consume(block: bytes) -> None:
        nonlocal consumed
        cancel.check()
        remaining.extend(block)
        count = len(remaining) // 4 * 4
        digest.update(bytes(remaining[:count]))
        del remaining[:count]
        consumed += count // 4
        if consumed > expected.frames:
            raise EncoderError("Decoded FLAC is longer than the source")
        progress(consumed)

    # Verification always uses our pinned decoder, including with a user encoder.
    from openaudiocopy_flac import executable

    run_process(
        (
            str(executable()),
            "--decode",
            "--silent",
            "--stdout",
            "--force-raw-format",
            "--endian=little",
            "--sign=signed",
            "--",
            str(path),
        ),
        cancel,
        stdout_sink=consume,
    )
    if remaining or digest.digest() != expected:
        raise EncoderError("Decoded FLAC PCM differs from the extracted audio")
    return CodecValidation(
        ValidationKind.IDENTICAL_PCM, expected.frames, digest.digest()
    )


def encoding_options(preset: OutputPreset) -> tuple[str, ...]:
    """The options that shape the file, without OAC's raw input format."""
    if not isinstance(preset.settings, FlacSettings):
        raise EncoderError("FLAC audio options require FLAC settings")
    return ("--verify", f"-{preset.settings.compression}")


def audio_options(preset: OutputPreset) -> tuple[str, ...]:
    return (
        "--silent",
        *encoding_options(preset),
        "--force-raw-format",
        "--endian=little",
        "--sign=signed",
        "--channels=2",
        "--bps=16",
        "--sample-rate=44100",
    )


def command(
    preset: OutputPreset,
    executable: str,
    source: str,
    destination: str,
    tag_arguments: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """The flac command OAC runs, with the user's own options after OAC's."""
    return (
        executable,
        *audio_options(preset),
        *check_extra_options("flac", preset.extra_options),
        f"--output-name={destination}",
        *tag_arguments,
        "--",
        source,
    )


def encode_flac(
    source: Path,
    destination: Path,
    expected: PcmDigest,
    tags: EncoderMetadata,
    preset: OutputPreset,
    identity: EncoderIdentity,
    cancel: CancellationToken,
    progress: Callable[[str, int], None],
) -> CodecValidation:
    assert isinstance(preset.settings, FlacSettings)
    with identity.executable.open("rb") as binary:
        if hashlib.file_digest(binary, "sha256").hexdigest() != identity.sha256:
            raise EncoderError("Encoder executable changed after preflight")
    progress("Encoding", 0)
    arguments = command(
        preset,
        str(identity.executable),
        str(source),
        str(destination),
        tuple(_tag_arguments(tags, destination.parent)),
    )
    run_process(arguments, cancel)
    progress("Checking decoded PCM", 0)
    return verify_flac(
        destination,
        expected,
        tags,
        preset,
        cancel,
        lambda done: progress("Checking decoded PCM", done),
    )


class FlacAdapter:
    audio_options = staticmethod(audio_options)
    encoding_options = staticmethod(encoding_options)
    command = staticmethod(command)
    validate_metadata = staticmethod(validate_metadata)
    resolve = staticmethod(resolve_encoder)
    encode = staticmethod(encode_flac)
    verify = staticmethod(verify_flac)
