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
    values = np.frombuffer(result, dtype=np.intc)
    present = values[values >= 0]
    if not len(present) or offset == 0:
        return result

    # array('i') rejects overflowing scalar results. NumPy otherwise wraps them
    # into negative mapping markers, so validate before writing any coordinates.
    if (
        int(present.min()) + offset < _POSITION_LIMITS.min
        or int(present.max()) + offset > _POSITION_LIMITS.max
    ):
        raise OverflowError("Translated word position exceeds the integer bounds")
    for first in range(0, len(values), 1024):
        cancel.check()
        chunk = values[first : first + 1024]
        np.add(chunk, np.int64(offset), out=chunk, where=chunk >= 0, casting="unsafe")
    return result
