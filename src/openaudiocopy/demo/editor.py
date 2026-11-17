"""Offline editing example: tones, a sweep, quiet noise, DC offset and clicks."""

import math
import struct
import wave
from collections.abc import Iterator
from pathlib import Path

from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.storage import PcmStorage
from openaudiocopy.audiofiles.metadata import FileMetadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioTags


class EditorExample:
    frames = 12 * 44100

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        if start < 0 or count < 0 or start + count > self.frames or count > 65536:
            raise ValueError("Example audio needs a bounded valid interval")
        result = bytearray()
        for frame in range(start, start + count):
            if frame % 2048 == 0:
                cancel.check()
            t = frame / 44100
            noise = ((frame * 1103515245 + 12345) >> 16) % 601 - 300
            if t < 1:
                left = right = noise
            elif t < 4:
                left = round(8500 * math.sin(2 * math.pi * 440 * t)) + noise
                right = round(7000 * math.sin(2 * math.pi * 880 * t)) + noise
            elif t < 8:
                elapsed = t - 4
                phase = 2 * math.pi * (100 * elapsed + 1400 * elapsed**2 / 2)
                left = round(9000 * math.sin(phase))
                right = round(9000 * math.sin(phase * 1.25))
            elif t < 10:
                left = 900 + round(2000 * math.sin(2 * math.pi * 220 * t))
                right = -600 + round(1500 * math.sin(2 * math.pi * 330 * t))
            else:
                left = right = 0
            if frame in (2 * 44100, 3 * 44100, 9 * 44100):
                left, right = 30000, -28000
            result.extend(struct.pack("<hh", left, right))
        cancel.check()
        return bytes(result)


def example_document(
    cancel: CancellationToken, directory: Path | None = None
) -> AudioDocument:
    source = EditorExample()
    storage = PcmStorage(directory)

    def blocks() -> Iterator[bytes]:
        for start in range(0, source.frames, 16384):
            yield source.read(start, min(16384, source.frames - start), cancel)

    snapshot = storage.append(blocks(), source.frames, cancel)
    tags = AudioTags((("TITLE", "Audio editor example"), ("ARTIST", "OpenAudioCopy")))
    return AudioDocument(storage, snapshot, FileMetadata(tags))


def write_import_example(path: Path, cancel: CancellationToken) -> Path:
    """Create two seconds of 96 kHz/24-bit WAV for the ordinary import prompt."""
    cancel.check()
    output = path.open("xb")
    try:
        with output, wave.open(output, "wb") as writer:
            writer.setparams((2, 3, 96000, 0, "NONE", ""))
            for start in range(0, 192000, 4096):
                cancel.check()
                block = bytearray()
                for frame in range(start, min(start + 4096, 192000)):
                    for frequency in (440, 880):
                        value = round(
                            0.5
                            * (1 << 23)
                            * math.sin(2 * math.pi * frequency * frame / 96000)
                        )
                        block.extend(value.to_bytes(3, "little", signed=True))
                writer.writeframesraw(block)
            cancel.check()
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path
