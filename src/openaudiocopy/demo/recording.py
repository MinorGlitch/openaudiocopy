"""Clocked synthetic input through the same capture and recording interfaces."""

import time

import numpy as np

from openaudiocopy.core.models.pcm import CD_PCM, PcmFormat

CONDITIONS = ("Clean input", "Input disconnected", "Input overrun")


def generated_input(start: int, frames: int, format: PcmFormat) -> bytes:
    positions = np.arange(start, start + frames, dtype=np.int64)
    # Integer periodic ramps make expected frames independent of a DSP library.
    limit = 1 << (format.bits_per_sample - 1)
    left = ((positions % 200) - 100) * (limit // 200)
    right = ((positions % 317) - 158) * (limit // 400)
    samples = left if format.channels == 1 else np.column_stack((left, right))
    return samples.astype("<i2" if format.bits_per_sample == 16 else "<i4").tobytes()


class VirtualInput:
    def __init__(self, condition: str = "Clean input") -> None:
        if condition not in CONDITIONS:
            raise ValueError("Unknown virtual recording condition")
        self.condition = condition
        self.format = CD_PCM
        self.position = 0
        self.started = 0.0
        self.closed = False

    def open(self, identifier: str, format: PcmFormat) -> None:
        if identifier != "virtual-input":
            raise ValueError("Unknown virtual input")
        self.format = format
        self.started = time.monotonic()
        self.position = 0
        self.closed = False

    def available_bytes(self) -> int:
        if self.closed:
            raise OSError("The virtual input was closed")
        due = int((time.monotonic() - self.started) * self.format.sample_rate)
        if (
            self.condition != "Clean input"
            and self.position >= self.format.sample_rate * 2
        ):
            raise OSError(
                "The recording input was disconnected"
                if self.condition == "Input disconnected"
                else "The input buffer overflowed; audio was lost"
            )
        return max(0, due - self.position) * self.format.frame_bytes

    def read(self, maximum: int) -> bytes:
        frames = min(maximum, self.available_bytes()) // self.format.frame_bytes
        result = generated_input(self.position, frames, self.format)
        self.position += frames
        return result

    def close(self) -> None:
        self.closed = True
