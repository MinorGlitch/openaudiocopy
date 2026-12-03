"""Output presets for the bundled codecs and the tags tests write with them."""

import io
import math
import struct
from pathlib import Path

from PIL import Image

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    AudioPicture,
    AudioTags,
    OpusSettings,
    OutputPreset,
)
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.adapter import adapter_for
from openaudiocopy.encoding.input import prepare_metadata

ALAC = OutputPreset(identifier="alac", name="ALAC", settings=AlacSettings())


OPUS = OutputPreset(identifier="opus", name="Opus", settings=OpusSettings())


def artwork(format: str, role: int, description: str) -> AudioPicture:
    data = io.BytesIO()
    Image.new("RGB", (8, 6), (17, 135, 212)).save(data, format=format)
    return AudioPicture(data.getvalue(), role=role, description=description)


def repeated_tags() -> AudioTags:
    return AudioTags(
        values=(
            ("ARTIST", "Artist One"),
            ("ARTIST", "Artist Two"),
            ("COMPOSER", "First"),
            ("COMPOSER", "Second"),
            ("GENRE", "Rock"),
            ("GENRE", "Alternative"),
            ("COMMENT", "Line one\nLine two"),
            ("COMMENT", "Another comment"),
            ("TRACKNUMBER", "2"),
            ("TRACKTOTAL", "12"),
            ("DISCNUMBER", "1"),
            ("DISCTOTAL", "3"),
            ("CUSTOM~FIELD", "Custom"),
            ("COMPILATION", "1"),
        ),
        pictures=(artwork("BMP", 3, "Front"), artwork("PNG", 4, "Back")),
    )


def pcm(frames: int = 44147) -> bytes:
    return b"".join(
        struct.pack(
            "<hh",
            round(15000 * math.sin(n * 0.131)),
            round(10000 * math.sin(n * 0.079)),
        )
        for n in range(frames)
    )


def encode(
    path: Path, preset: OutputPreset, audio: bytes, tags: AudioTags | None = None
) -> CodecValidation:
    source = path.with_suffix(".pcm")
    source.write_bytes(audio)
    digest = PcmChecksums()
    digest.update(audio)
    token = CancellationToken()
    adapter = adapter_for(preset)
    metadata = prepare_metadata(tags or AudioTags(), preset)
    adapter.validate_metadata(metadata)
    try:
        validation = adapter.encode(
            source,
            path,
            digest.digest(),
            metadata,
            preset,
            adapter.resolve(preset, token),
            token,
            lambda *_: None,
        )
    finally:
        source.unlink()
    assert validation is not None
    return validation


def decode(path: Path, start: int = 0, end: int | None = None) -> bytes:
    source = FileSource.inspect(path)
    output = bytearray()
    region = SampleRange(
        SampleFramePosition(start),
        SampleFramePosition(source.frames if end is None else end),
    )
    source.stream((region,), CancellationToken(), output.extend)
    return bytes(output)
