"""Measure a completed recording through the shared full-file PCM reader."""

import math
from pathlib import Path

import numpy as np

from openaudiocopy.audiofiles.native_pcm import NativePcmFile
from openaudiocopy.core.control import CancellationToken


def recording_peak(path: Path, cancel: CancellationToken) -> tuple[float | None, ...]:
    source = NativePcmFile.inspect(path)
    format = source.format
    if format.bits_per_sample not in (16, 32) or format.channels not in (1, 2):
        raise ValueError("Unsupported recording format")
    peaks = np.zeros(format.channels, dtype=np.int64)

    def consume(pcm: bytes) -> None:
        values = np.frombuffer(pcm, dtype=f"<i{format.bits_per_sample // 8}")
        values = values.astype(np.int64).reshape(-1, format.channels)
        if values.size:
            np.maximum(peaks, np.abs(values).max(axis=0), out=peaks)

    source.stream(cancel, consume)
    scale = 1 << (format.bits_per_sample - 1)
    return tuple(20 * math.log10(int(peak) / scale) if peak else None for peak in peaks)
