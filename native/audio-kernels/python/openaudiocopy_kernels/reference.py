"""Readable arithmetic oracles for tests and benchmarks, never an implicit fallback."""

import struct
import sys
from array import array


def _scale(value: int, numerator: int, denominator: int) -> int:
    magnitude = abs(value) * numerator // denominator
    return -magnitude if value < 0 else magnitude


def _samples(pcm: bytes) -> array[int]:
    if len(pcm) % 4:
        raise ValueError("PCM must contain complete stereo frames")
    words = array("h")
    words.frombytes(pcm)
    if sys.byteorder != "little":
        words.byteswap()
    return words


def _pcm(words: array[int]) -> bytes:
    if sys.byteorder != "little":
        words.byteswap()
    return words.tobytes()


def pcm_gain(pcm: bytes, numerator: int, denominator: int) -> bytes:
    words = _samples(pcm)
    for index, value in enumerate(words):
        words[index] = max(-32768, min(32767, _scale(value, numerator, denominator)))
    return _pcm(words)


def pcm_fade(pcm: bytes, first: int, frames: int, fade_in: int, fade_out: int) -> bytes:
    words = _samples(pcm)
    for index in range(len(pcm) // 4):
        position = first + index
        for channel in (0, 1):
            word = index * 2 + channel
            value = words[word]
            if fade_out and position > frames - fade_out:
                value = _scale(value, frames - position, fade_out)
            if position < fade_in:
                value = _scale(value, position, fade_in)
            words[word] = value
    return _pcm(words)


def pcm_peak(pcm: bytes) -> int:
    """Original two-pass signed-word scan, retained for differential timings."""
    if len(pcm) % 4:
        raise ValueError("PCM must contain complete stereo frames")
    words = array("h")
    words.frombytes(pcm)
    if sys.byteorder != "little":
        words.byteswap()
    return max(abs(min(words)), abs(max(words))) if words else 0


def accuraterip(pcm: bytes, first: int, count: int, weight: int) -> tuple[int, int]:
    selected = memoryview(pcm)[first * 4 : (first + count) * 4]
    low = folded = 0
    for position, (word,) in enumerate(struct.iter_unpack("<I", selected), weight):
        product = position * word
        low += product
        folded += (product & 0xFFFFFFFF) + (product >> 32)
    return low & 0xFFFFFFFF, folded & 0xFFFFFFFF


class Syndromes:
    """Original packed-integer recurrence, independent of native lookup tables."""

    def __init__(self, lanes: int, count: int) -> None:
        self.values = [0] * count
        self._low = int.from_bytes(b"\xff\x7f" * lanes, "little")
        self._ones = int.from_bytes(b"\x01\x00" * lanes, "little")

    def update(self, pcm: bytes) -> None:
        words = int.from_bytes(pcm, "little")
        for index, value in enumerate(self.values):
            for _ in range(index):
                value = ((value & self._low) << 1) ^ (
                    ((value >> 15) & self._ones) * 0x100B
                )
            self.values[index] = value ^ words

    def column(self, lane: int) -> tuple[int, ...]:
        return tuple((value >> (16 * lane)) & 0xFFFF for value in self.values)
