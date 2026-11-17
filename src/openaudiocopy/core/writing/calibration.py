"""Unique, quiet test audio and bounded sample-displacement measurements."""

import hashlib
import re
import sys
from array import array
from dataclasses import dataclass

TEST_SECTORS = 900
TEST_FRAMES = TEST_SECTORS * 588
WINDOW_FRAMES = 4096
SEARCH_FRAMES = 11760
WINDOW_STARTS = (2 * 44100, 6 * 44100, 10 * 44100)
PATTERN_BLOCK_FRAMES = 1024
PATTERN_VERSION = 1


def validate_test_id(test_id: str) -> None:
    if not isinstance(test_id, str) or not re.fullmatch(r"[a-f0-9]{32}", test_id):
        raise ValueError("Invalid offset test identifier")


def pattern_pcm(test_id: str, start: int, frames: int) -> bytes:
    """Generate addressed PCM, independent of the caller's buffer size.

    SHAKE blocks are addressed separately so regeneration never needs a whole
    disc. The signed samples are reduced to about -30 dBFS. A fresh test ID binds
    the recorded audio to its receipt instead of recognizing any test CD.
    """
    validate_test_id(test_id)
    if (
        type(start) is not int
        or type(frames) is not int
        or start < 0
        or not 0 <= frames <= 65536
        or start + frames > TEST_FRAMES
    ):
        raise ValueError("Offset test request is outside the pattern")

    first = start // PATTERN_BLOCK_FRAMES
    last = (start + frames + PATTERN_BLOCK_FRAMES - 1) // PATTERN_BLOCK_FRAMES
    seed = b"OpenAudioCopy writer calibration 1\0" + bytes.fromhex(test_id)
    result = bytearray()
    for index in range(first, last):
        values = array("h")
        values.frombytes(
            hashlib.shake_256(seed + index.to_bytes(8, "little")).digest(
                PATTERN_BLOCK_FRAMES * 4
            )
        )
        if sys.byteorder != "little":
            values.byteswap()
        values = array("h", (value >> 5 for value in values))
        if sys.byteorder != "little":
            values.byteswap()
        result.extend(values.tobytes())

    offset = (start - first * PATTERN_BLOCK_FRAMES) * 4
    return bytes(result[offset : offset + frames * 4])


@dataclass(frozen=True, slots=True)
class WindowMatch:
    start: int
    shifts: tuple[int, ...]

    def __post_init__(self) -> None:
        if self.start not in WINDOW_STARTS:
            raise ValueError("Unknown offset test window")
        if self.shifts != tuple(sorted(set(self.shifts))) or any(
            type(value) is not int or abs(value) > SEARCH_FRAMES
            for value in self.shifts
        ):
            raise ValueError("Invalid offset test matches")


def match_window(test_id: str, start: int, observed: bytes) -> WindowMatch:
    if start not in WINDOW_STARTS:
        raise ValueError("Unknown offset test window")
    if len(observed) != (WINDOW_FRAMES + 2 * SEARCH_FRAMES) * 4:
        raise ValueError("Incomplete offset test window")
    expected = pattern_pcm(test_id, start, WINDOW_FRAMES)
    shifts = []
    position = observed.find(expected)
    while position >= 0:
        if position % 4 == 0:
            shifts.append(position // 4 - SEARCH_FRAMES)
        position = observed.find(expected, position + 1)
    return WindowMatch(start=start, shifts=tuple(shifts))


def combined_offset(windows: tuple[WindowMatch, ...]) -> int | None:
    if tuple(window.start for window in windows) != WINDOW_STARTS:
        return None
    if any(len(window.shifts) != 1 for window in windows):
        return None
    shifts = {window.shifts[0] for window in windows}
    return next(iter(shifts)) if len(shifts) == 1 else None
