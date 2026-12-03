"""EAC's offset test CD: its audio, and finding its marker in a read.

As in EAC 1.8, the disc is one audio track. The stream starts with silence,
then repeats one 26-sector block of quiet pseudo-random samples (each 0 to 31)
from EAC's generator, seeded with 555. One block also carries a marker of
eighteen rising sample values at sector 111,109. EAC's "Detect read sample
offset correction" recognises the disc by its CDDB ID and finds the marker
in forty sectors read from sector 111,091. A disc OpenAudioCopy writes is
therefore measured by EAC, and a disc EAC writes is measured here.

All positions are sectors and sample frames from the start of track 1.
"""

from dataclasses import dataclass
from functools import cache

SECTOR_FRAMES = 588
SECTOR_BYTES = SECTOR_FRAMES * 4

# The disc's length. EAC knows the disc by its CDDB ID; a track of 129,975 to
# 130,049 sectors has that ID.
TEST_SECTORS = 130_000
TEST_FRAMES = TEST_SECTORS * SECTOR_FRAMES
DISC_ID = 0x0206C501
DISC_NAME = "EAC Offset CD"

SEED = 555
BLOCK_SECTORS = 26
BLOCK_BYTES = BLOCK_SECTORS * SECTOR_BYTES
# EAC's stream begins with the 150 pregap sectors and sends whole silent
# blocks until a block would start after the track start. Blocks of the
# pattern therefore start at sector 6, and sectors 0 to 5 are silent.
FIRST_BLOCK_SECTOR = -150 + 6 * BLOCK_SECTORS

MARKER_SECTOR = 111_109
MARKER_BYTE = 1980
MARKER = bytes(byte for value in range(32, 68, 2) for byte in (value, 0))
SIGNATURE = MARKER[:32]

# EAC reads forty sectors from here and searches around the twentieth.
SEARCH_SECTOR = 111_091
SEARCH_SECTORS = 40
SEARCH_CENTER = 20 * SECTOR_BYTES
# The marker lies this many samples before the centre on an exact disc.
REFERENCE = (
    SEARCH_CENTER - ((MARKER_SECTOR - SEARCH_SECTOR) * SECTOR_BYTES + MARKER_BYTE)
) // 4
MAX_SHIFT = 11_759
MEASURE_LIMIT = REFERENCE + MAX_SHIFT


class _Generator:
    """EAC's random numbers: an additive generator over 55 words."""

    def __init__(self, seed: int) -> None:
        words = [0] * 56
        words[1] = seed & 0xFFFFFFFF
        for index in range(2, 56):
            words[index] = (words[index - 1] * 9821 + 1) & 0xFFFFFFFF
        self.words = words
        self.j = 0
        self.k = 31
        for _ in range(220):
            self._step()

    def _step(self) -> int:
        self.j = self.j % 55 + 1
        self.k = self.k % 55 + 1
        words = self.words
        words[self.j] = (words[self.j] + words[self.k]) & 0xFFFFFFFF
        return words[self.j]

    def below(self, bound: int) -> int:
        return self._step() % bound


@cache
def pattern_block() -> bytes:
    """The 26-sector block: little-endian samples of 0 to 31."""
    generator = _Generator(SEED)
    return bytes(
        byte for _ in range(BLOCK_BYTES // 2) for byte in (generator.below(32), 0)
    )


def offset_test_pcm(start: int, frames: int) -> bytes:
    """The disc's audio from a sample frame of track 1, made on demand."""
    if (
        type(start) is not int
        or type(frames) is not int
        or start < 0
        or frames < 0
        or start + frames > TEST_FRAMES
    ):
        raise ValueError("Offset test request is outside the disc")
    first = start * 4
    end = first + frames * 4
    silent_end = FIRST_BLOCK_SECTOR * SECTOR_BYTES

    result = bytearray()
    if first < silent_end:
        result += bytes(min(end, silent_end) - first)
    position = max(first, silent_end)
    block = pattern_block()
    while position < end:
        within = (position - silent_end) % BLOCK_BYTES
        count = min(BLOCK_BYTES - within, end - position)
        result += block[within : within + count]
        position += count

    marker = MARKER_SECTOR * SECTOR_BYTES + MARKER_BYTE
    for index, value in enumerate(MARKER):
        if first <= marker + index < end:
            result[marker + index - first] = value
    return bytes(result)


@dataclass(frozen=True, slots=True)
class MarkerSearch:
    """EAC's result for forty sectors read from sector 111,091.

    `offset` is the value EAC shows: on a disc written with no write offset,
    the combined read/write offset of the writer and this reader; on a disc
    written with the writer's correct offset, the reader's own read offset.
    """

    offset: int | None
    # Whether the whole read matches the test audio at that offset, so that a
    # damaged or different disc is not given a value.
    confirmed: bool


def search_marker(window: bytes) -> MarkerSearch:
    """Find the marker as EAC does, then check the rest of the read."""
    if len(window) != SEARCH_SECTORS * SECTOR_BYTES:
        raise ValueError("The offset test read is incomplete")
    best: tuple[int, int] | None = None
    position = window.find(SIGNATURE)
    while position >= 0:
        if position % 4 == 0:
            distance = position - SEARCH_CENTER
            shift = abs(distance) // 4
            # EAC tries the later position first at each distance.
            rank = (shift, 0 if distance >= 0 else 1)
            if shift <= MAX_SHIFT and (best is None or rank < best):
                best = rank
        position = window.find(SIGNATURE, position + 1)
    if best is None:
        return MarkerSearch(offset=None, confirmed=False)
    shift, side = best
    offset = REFERENCE + shift if side == 0 else REFERENCE - shift
    return MarkerSearch(offset=offset, confirmed=_matches(window, offset))


def _matches(window: bytes, offset: int) -> bool:
    """Compare the read with the test audio displaced by the offset."""
    first = SEARCH_SECTOR * SECTOR_FRAMES - offset
    frames = len(window) // 4
    start = max(first, 0)
    end = min(first + frames, TEST_FRAMES)
    if end - start < frames // 2:
        return False
    expected = offset_test_pcm(start, end - start)
    return window[(start - first) * 4 : (end - first) * 4] == expected
