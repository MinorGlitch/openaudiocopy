"""Digests of a pass's delivered audio in fixed blocks of the disc.

A Test & Copy compares whole-track CRCs. To show where the two passes differ,
each pass also keeps one digest for every block of COMPARISON_SECTORS sectors
that its output audio covers, and Copy's blocks are compared with Test's.

The blocks are counted from sector zero of the disc and addressed by source
frames, the audio's position on the disc before offset correction. The secure
reader's own blocks begin wherever a read begins and are shorter on a drive
with short commands, and a file's frames move with the offset correction and
gap policy; blocks fixed on the disc hold the same audio in both passes.
"""

import hashlib
from collections.abc import Iterable

from openaudiocopy.core.models.units import (
    FRAME_BYTES,
    FRAMES_PER_SECTOR,
    SampleFramePosition,
    SampleRange,
)

# The secure reader's block size: damage is reread a block at a time too.
COMPARISON_SECTORS = 20
COMPARISON_FRAMES = COMPARISON_SECTORS * FRAMES_PER_SECTOR
DIGEST_BYTES = 16


class BlockDigests:
    """Collect the digests of one pass, fed in the order the audio is delivered."""

    def __init__(self) -> None:
        self._digests: dict[SampleRange, bytes] = {}
        self._start: SampleFramePosition | None = None
        self._end: SampleFramePosition | None = None
        self._hash = hashlib.blake2b(digest_size=DIGEST_BYTES)

    def update(self, source_start: SampleFramePosition, pcm: bytes) -> None:
        """Add audio that begins at a source frame."""
        view = memoryview(pcm)
        position = source_start
        offset = 0

        while offset < len(pcm):
            block_end = (position // COMPARISON_FRAMES + 1) * COMPARISON_FRAMES
            end = min(block_end, position + (len(pcm) - offset) // FRAME_BYTES)
            if self._end != position or position % COMPARISON_FRAMES == 0:
                # Audio that does not continue the open block starts another.
                self._close()
                self._start = position

            size = (end - position) * FRAME_BYTES
            self._hash.update(view[offset : offset + size])
            self._end = SampleFramePosition(end)
            offset += size
            position = SampleFramePosition(end)

    def result(self) -> dict[SampleRange, bytes]:
        """Return each block's covered source frames and their digest."""
        self._close()
        return dict(self._digests)

    def _close(self) -> None:
        if self._start is not None and self._end is not None:
            self._digests[SampleRange(self._start, self._end)] = self._hash.digest()
        self._start = None
        self._end = None
        self._hash = hashlib.blake2b(digest_size=DIGEST_BYTES)


def differing_ranges(
    test: dict[SampleRange, bytes], copy: dict[SampleRange, bytes]
) -> tuple[SampleRange, ...]:
    """Return the source frames of the blocks whose two passes differ.

    Only blocks that both passes covered alike are compared. Adjacent blocks
    are merged into one range.
    """
    differing = (
        source
        for source, digest in copy.items()
        if source in test and test[source] != digest
    )
    return _merged(sorted(differing, key=lambda source: source.start))


def _merged(ranges: Iterable[SampleRange]) -> tuple[SampleRange, ...]:
    merged: list[SampleRange] = []
    for item in ranges:
        if merged and merged[-1].end == item.start:
            merged[-1] = SampleRange(merged[-1].start, item.end)
        else:
            merged.append(item)
    return tuple(merged)
