"""Input files for the audio comparison window."""

import random
from collections.abc import Iterator
from pathlib import Path

from support.audio import write_audio


def pcm(frames: int, seed: int = 73) -> bytes:
    rng = random.Random(seed)
    return b"".join(rng.getrandbits(32).to_bytes(4, "little") for _ in range(frames))


def blocks(data: bytes, size: int) -> Iterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


def inputs(tmp_path: Path) -> tuple[Path, Path, bytes, bytes]:
    a, b = tmp_path / "a.wav", tmp_path / "b.flac"
    first = pcm(2000)
    second = bytearray(first)
    second[4000:4004] = b"bad!"
    second = pcm(47, seed=9) + bytes(second)
    write_audio(a, first)
    write_audio(b, second)
    return a, b, first, second
