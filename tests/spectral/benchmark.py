"""Manual bounded-memory benchmark: uv run python tests/spectral/benchmark.py."""

import math
import struct
import time
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.spectral import (
    SpectralSettings,
    analyze_overview,
    analyze_peaks,
    analyze_tile,
    rasterize,
)


class Album:
    frames = 54 * 60 * 44100

    def __init__(self) -> None:
        self.block = b"".join(
            struct.pack(
                "<hh",
                round(16000 * math.sin(2 * math.pi * 37 * n / 1024)),
                round(8000 * math.cos(2 * math.pi * 101 * n / 1024)),
            )
            for n in range(1024)
        )
        self.largest_read = 0

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        self.largest_read = max(self.largest_read, count)
        offset = start % 1024
        repeated = self.block * ((offset + count + 1023) // 1024)
        return repeated[offset * 4 : (offset + count) * 4]


def timed[T](label: str, operation: Callable[[], T]) -> T:
    started = time.perf_counter()
    result = operation()
    print(f"{label}: {time.perf_counter() - started:.3f}s", flush=True)
    return result


def main() -> None:
    source = Album()
    settings = SpectralSettings()
    cancel = CancellationToken()
    timed(
        "256 detailed columns",
        lambda: analyze_tile(source, settings, 20, 256, cancel),
    )
    overview = timed(
        "54-minute spectral overview, 1024 columns",
        lambda: analyze_overview(source, settings, 0, source.frames, 1024, cancel),
    )
    timed("RGB rendering", lambda: rasterize(overview, 256))
    timed(
        "54-minute peak envelope, 1024 columns",
        lambda: analyze_peaks(source, 0, source.frames, 1024, cancel),
    )
    print(f"Largest read: {source.largest_read} frames")


if __name__ == "__main__":
    main()
