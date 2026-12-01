"""Tones, scans and encoding requests for loudness tests."""

import math
import struct
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import Loudness
from openaudiocopy.core.loudness.scanner import LoudnessScanner
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.adapter import adapter_for
from openaudiocopy.encoding.model import EncodingRequest, PcmInput


def request(
    root: Path, name: str, preset: OutputPreset, *, batch: str | None = None
) -> EncodingRequest:
    root.mkdir(exist_ok=True, parents=True)
    raw = root / f"{name}.pcm"
    pcm = tone(1, amplitude=8192 if name == "one" else 2048)
    raw.write_bytes(pcm)
    checksum = PcmChecksums()
    checksum.update(pcm)
    return EncodingRequest(
        source=PcmInput(raw, checksum.digest()),
        destination=root / f"{name}.{preset.codec}",
        preset=preset,
        identity=adapter_for(preset).resolve(preset, CancellationToken()),
        tags=AudioTags((("TITLE", name), ("ARTIST", "First"), ("ARTIST", "Second"))),
        track_numbers=(1,),
        batch_id=batch,
        source_filename=f"{name}.wav",
    )


def tone(seconds: int = 3, amplitude: int = 8192, frequency: int = 1000) -> bytes:
    return b"".join(
        struct.pack("<hh", value, value)
        for i in range(seconds * 44100)
        for value in (round(amplitude * math.sin(2 * math.pi * frequency * i / 44100)),)
    )


def scan(pcm: bytes, chunk: int = 8192) -> Loudness:
    scanner = LoudnessScanner()
    for offset in range(0, len(pcm), chunk * 4):
        scanner.update(pcm[offset : offset + chunk * 4])
    return scanner.result()
