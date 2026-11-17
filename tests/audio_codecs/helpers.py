import math
import struct
from pathlib import Path

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.adapter import adapter_for
from openaudiocopy.encoding.input import prepare_metadata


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
        return adapter.encode(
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


def decode(path: Path, start: int = 0, end: int | None = None) -> bytes:
    source = FileSource.inspect(path)
    output = bytearray()
    region = SampleRange(
        SampleFramePosition(start),
        SampleFramePosition(source.frames if end is None else end),
    )
    source.stream((region,), CancellationToken(), output.extend)
    return bytes(output)
