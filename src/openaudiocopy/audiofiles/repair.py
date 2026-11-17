"""Write corrected lossless audio while preserving the container's metadata."""

import os
import struct
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.loudness.tags import removal
from openaudiocopy.core.models.encoding import AlacSettings, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums, PcmDigest
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.encoding.alac import AlacAdapter
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import EncoderMetadata

from .source import FileSource
from .tagging import flac, mp4


def _copy(source: Path, destination: Path, cancel: CancellationToken) -> None:
    with source.open("rb") as src, destination.open("xb") as dst:
        while block := src.read(262144):
            cancel.check()
            dst.write(block)


def _wave_data(path: Path) -> int:
    with path.open("rb") as stream:
        stream.seek(12)
        while header := stream.read(8):
            name, size = struct.unpack("<4sI", header)
            if name == b"data":
                return stream.tell()
            stream.seek(size + size % 2, 1)
    raise ValueError("The WAV file has no audio data")


def _flac_metadata(
    original: Path, encoded: Path, destination: Path, cancel: CancellationToken
) -> None:
    previous = flac.inspect(original)
    changed = flac.update(previous, removal())
    encoded_info = flac.inspect(encoded)
    # STREAMINFO and SEEKTABLE describe encoded audio bytes. Everything else,
    # including repeated comments, linked artwork and embedded CUE data, survives.
    items = [(k, data) for k, data in flac.blocks(encoded_info.prefix) if k in (0, 3)]
    items.extend((k, data) for k, data in flac.blocks(changed) if k not in (0, 3))
    with destination.open("xb") as dst, encoded.open("rb") as src:
        dst.write(b"fLaC")
        for index, (kind, data) in enumerate(items):
            last = 128 if index == len(items) - 1 else 0
            dst.write(bytes((kind | last,)) + len(data).to_bytes(3, "big") + data)
        src.seek(encoded_info.audio_start)
        while block := src.read(262144):
            cancel.check()
            dst.write(block)


def write_repaired(
    source: FileSource,
    start: int,
    patch: AudioPatch,
    destination: Path,
    cancel: CancellationToken,
) -> PcmDigest:
    source.check_identity()
    raw = destination.with_suffix(".pcm")
    digest = PcmChecksums()
    position = start
    try:
        with raw.open("xb") as stream:

            def consume(data: bytes) -> None:
                nonlocal position
                fixed = patch.apply(PcmBlock(SampleFramePosition(position), data, True))
                stream.write(fixed.pcm)
                digest.update(fixed.pcm)
                position += fixed.frames

            source.stream(
                (
                    SampleRange(
                        SampleFramePosition(0), SampleFramePosition(source.frames)
                    ),
                ),
                cancel,
                consume,
            )
        expected = digest.digest()
        if source.path.suffix.lower() == ".flac":
            preset = OutputPreset(name="Repair FLAC")
            identity = resolve_encoder(preset, cancel)
            encoded = destination.with_suffix(".encoded.flac")
            try:
                encode_flac(
                    raw,
                    encoded,
                    expected,
                    EncoderMetadata(),
                    preset,
                    identity,
                    cancel,
                    lambda *_: None,
                )
                _flac_metadata(source.path, encoded, destination, cancel)
            finally:
                encoded.unlink(missing_ok=True)
        elif source.path.suffix.lower() == ".m4a":
            preset = OutputPreset(
                identifier="alac", name="Repair ALAC", settings=AlacSettings()
            )
            identity = AlacAdapter.resolve(preset, cancel)
            AlacAdapter.encode(
                raw,
                destination,
                expected,
                EncoderMetadata(),
                preset,
                identity,
                cancel,
                lambda *_: None,
            )
            mp4.restore_metadata(source.path, destination, removal())
        else:
            _copy(source.path, destination, cancel)
            offset = _wave_data(destination)
            with destination.open("r+b") as dst, raw.open("rb") as src:
                dst.seek(offset)
                while block := src.read(262144):
                    cancel.check()
                    dst.write(block)
        os.chmod(destination, source.path.stat().st_mode & 0o777)
        source.check_identity()

        # Check the final container, after restoring metadata, with the same reader
        # used for original verification. No encoder success flag substitutes for it.
        actual = PcmChecksums()
        final = FileSource.inspect(destination, cancel)
        final.stream(
            (SampleRange(SampleFramePosition(0), SampleFramePosition(final.frames)),),
            cancel,
            actual.update,
        )
        if actual.digest() != expected:
            raise ValueError("Saved repair audio differs from the validated PCM")
        return expected
    finally:
        raw.unlink(missing_ok=True)
