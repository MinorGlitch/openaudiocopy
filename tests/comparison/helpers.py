"""Independent synthetic PCM with no dependency on comparison algorithms."""

import random
from collections.abc import Iterator


def pcm(frames: int, seed: int = 73) -> bytes:
    rng = random.Random(seed)
    return b"".join(rng.getrandbits(32).to_bytes(4, "little") for _ in range(frames))


def blocks(data: bytes, size: int) -> Iterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]
