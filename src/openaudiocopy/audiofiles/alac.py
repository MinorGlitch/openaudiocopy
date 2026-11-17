"""Addressed ALAC decoding through the bundled reference executable."""

import struct
from collections.abc import Callable
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.encoding.process import run_process

from .pcm_stream import PcmSlice


class _WaveOutput:
    def __init__(self, output: PcmSlice) -> None:
        self.output = output
        self.pending = bytearray()
        self.header = False
        self.format = False
        self.audio = False

    def write(self, block: bytes) -> None:
        if self.audio:
            self.output.write(block)
            return
        self.pending.extend(block)
        if not self.header:
            if len(self.pending) < 12:
                return
            if self.pending[:4] != b"RIFF" or self.pending[8:12] != b"WAVE":
                raise ValueError("ALAC decoder did not return WAV audio")
            del self.pending[:12]
            self.header = True

        while len(self.pending) >= 8:
            name, size = struct.unpack_from("<4sI", self.pending)
            if name == b"data":
                if not self.format:
                    raise ValueError("ALAC decoder omitted the PCM format")
                self.audio = True
                self.output.write(bytes(self.pending[8:]))
                self.pending.clear()
                return
            if size > 65536:
                raise ValueError("ALAC decoder returned an excessive WAV header")
            end = 8 + size + size % 2
            if len(self.pending) < end:
                return
            if name == b"fmt ":
                if size < 16:
                    raise ValueError("ALAC decoder returned an invalid PCM format")
                kind, channels, rate, _, align, bits = struct.unpack_from(
                    "<HHIIHH", self.pending, 8
                )
                if (kind, channels, rate, align, bits) != (1, 2, 44100, 4, 16):
                    raise ValueError("ALAC decoder changed the PCM format")
                self.format = True
            del self.pending[:end]

    def finish(self) -> None:
        if not self.audio:
            raise ValueError("ALAC decoder returned no audio")
        self.output.finish()


def stream_alac(
    path: Path,
    region: SampleRange,
    cancel: CancellationToken,
    consume: Callable[[bytes], None],
) -> None:
    from openaudiocopy_alac import executable

    output = _WaveOutput(
        PcmSlice(
            region.frames,
            SampleRange(SampleFramePosition(0), SampleFramePosition(region.frames)),
            consume,
        )
    )
    run_process(
        (
            str(executable()),
            "--silent",
            "--decode",
            "--no-dither",
            "--start",
            f"{region.start}s",
            "--end",
            f"{region.end}s",
            "-o",
            "-",
            str(path),
        ),
        cancel,
        stdout_sink=output.write,
    )
    output.finish()
