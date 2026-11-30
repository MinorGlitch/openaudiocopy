"""Find where a read's audio lies when it is not at the read's address.

A drive that loses its place returns intact audio from another position. Such
a read can be found in the audio delivered around it, which measures how far
the drive strayed. The measurement describes a read; it selects no audio.
"""

from collections import Counter

import numpy as np

from openaudiocopy.core.models.units import FRAME_BYTES, SECTOR_BYTES

from .vote import NEAR_MATCH_DIVISOR

# One sector found elsewhere can be a coincidence of the recording.
MATCHING_SECTORS = 2

# A sector holding fewer distinct stereo frames, silence or a steady tone,
# occurs at many positions and identifies none of them.
DISTINCT_FRAMES = 32


def displacement_frames(read: bytes, known: bytes, address: int) -> int | None:
    """Return how far a read's audio lies from its address, in stereo frames.

    `known` is audio at established positions and `address` the byte in it at
    which the read was requested; the read may begin before it or run past its
    end. A negative result is audio from earlier on the disc. None means the
    read lies at its address, or its audio was not found.
    """
    found: Counter[int] = Counter()

    for begin in range(0, len(read) - SECTOR_BYTES + 1, SECTOR_BYTES):
        sector = read[begin : begin + SECTOR_BYTES]
        home = address + begin
        if home >= 0 and _same_audio(sector, known[home : home + SECTOR_BYTES]):
            continue

        position = _only_position(sector, known)
        if position is not None:
            found[(position - home) // FRAME_BYTES] += 1

    if not found:
        return None

    frames, sectors = found.most_common(1)[0]
    if sectors < MATCHING_SECTORS:
        return None
    return frames


def _same_audio(sector: bytes, at_address: bytes) -> bool:
    """Apply the vote's rule for two reads of the same audio."""
    if len(at_address) != len(sector):
        return False

    mismatches = np.count_nonzero(
        np.frombuffer(sector, dtype=np.uint8)
        != np.frombuffer(at_address, dtype=np.uint8)
    )
    return int(mismatches) * NEAR_MATCH_DIVISOR < len(sector)


def _only_position(sector: bytes, known: bytes) -> int | None:
    """Return the byte at which a sector's audio occurs, if it occurs once."""
    if np.unique(np.frombuffer(sector, dtype="<u4")).size < DISTINCT_FRAMES:
        return None

    first = _frame_aligned(sector, known, 0)
    if first < 0:
        return None
    if _frame_aligned(sector, known, first + FRAME_BYTES) >= 0:
        return None
    return first


def _frame_aligned(sector: bytes, known: bytes, begin: int) -> int:
    while True:
        position = known.find(sector, begin)
        if position < 0 or position % FRAME_BYTES == 0:
            return position
        begin = position + 1
