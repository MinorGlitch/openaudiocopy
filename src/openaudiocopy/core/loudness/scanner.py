"""Streaming stereo CD-PCM analysis with bounded loudness history."""

import math
import struct

from openaudiocopy_kernels import LoudnessBlocks

from .model import MAX_BLOCK_BYTES, Loudness


class LoudnessScanner:
    def __init__(self) -> None:
        self._filter = LoudnessBlocks()
        self._frames = 0
        self._peak = 0.0
        self._energies = bytearray()

    def update(self, pcm: bytes) -> None:
        if len(pcm) % 4:
            raise ValueError("Loudness input contains an incomplete stereo frame")
        blocks, peak = self._filter.update(pcm)
        self._frames += len(pcm) // 4
        self._peak = max(self._peak, peak)

        for value in blocks:
            if value < -70 or not math.isfinite(value):
                continue
            if len(self._energies) + 8 > MAX_BLOCK_BYTES:
                raise ValueError("Loudness measurements exceed the 128 MiB limit")
            self._energies.extend(struct.pack("<d", 10 ** ((value + 0.691) / 10)))

    def result(self) -> Loudness:
        return Loudness(
            frames=self._frames,
            peak=self._peak,
            energies=bytes(self._energies),
        )
