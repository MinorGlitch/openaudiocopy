"""Write and read 16-bit WAV audio for tests."""

import wave
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import EncoderMetadata
from support.encoding import decode


def read_wave(path: Path) -> bytes:
    with wave.open(str(path), "rb") as stream:
        return stream.readframes(stream.getnframes())


def write_audio(path: Path, pcm: bytes, tags: tuple[tuple[str, str], ...] = ()) -> None:
    if path.suffix == ".flac":
        raw = path.with_suffix(".pcm")
        raw.write_bytes(pcm)
        digest = PcmChecksums()
        digest.update(pcm)
        token = CancellationToken()
        preset = OutputPreset()
        encode_flac(
            raw,
            path,
            digest.digest(),
            EncoderMetadata(tags),
            preset,
            resolve_encoder(preset, token),
            token,
            lambda *_: None,
        )
        raw.unlink()
        return
    with wave.open(str(path), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(pcm)


def read_audio(path: Path) -> bytes:
    if path.suffix == ".flac":
        return decode(path)
    with wave.open(str(path), "rb") as stream:
        return stream.readframes(stream.getnframes())
