"""Build and translate independent original-word position arrays."""

from array import array

import numpy as np

from openaudiocopy.core.control import CancellationToken

MAX_PACKET_WORDS = 96_000
_ITEM_BYTES = array("i").itemsize
_WORD_POSITIONS = memoryview(array("i", range(MAX_PACKET_WORDS)).tobytes())
_POSITION_LIMITS = np.iinfo(np.intc)


def word_positions(start: int, end: int) -> array[int]:
    if (
        type(start) is not int
        or type(end) is not int
        or not 0 <= start <= end <= MAX_PACKET_WORDS
    ):
        raise ValueError("Word-position range exceeds the packet bounds")

    positions = array("i")
    positions.frombytes(_WORD_POSITIONS[start * _ITEM_BYTES : end * _ITEM_BYTES])
    return positions


def offset_positions(
    positions: array[int], offset: int, cancel: CancellationToken
) -> array[int]:
    """Translate original coordinates while preserving negative mapping markers."""
    cancel.check()
    result = array("i", positions)
    if offset == 0:
        return result

    values = np.frombuffer(result, dtype=np.intc)
    for first in range(0, len(values), 8192):
        cancel.check()
        chunk = values[first : first + 8192]
        maximum = int(chunk.max())
        if maximum < 0:
            continue

        # Coordinates are nonnegative. Only a shift below INT_MIN needs a
        # separate lower-bound check amongst the present coordinates.
        present = chunk >= 0
        if maximum + offset > _POSITION_LIMITS.max or (
            offset < _POSITION_LIMITS.min
            and int(chunk[present].min()) + offset < _POSITION_LIMITS.min
        ):
            raise OverflowError("Translated word position exceeds the integer bounds")
        np.add(chunk, offset, out=chunk, where=present, dtype=np.int64)
    return result
