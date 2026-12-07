"""Bounded streaming state for exact and shifted whole-program verification."""

import zlib

from openaudiocopy_kernels import CTDBWindow, Syndromes

from .crc import apply, shift_matrix
from .disc import MAX_OFFSET, STRIDE_FRAMES, CTDBDisc
from .field import power


class CTDBAccumulator:
    def __init__(self, disc: CTDBDisc, syndrome_count: int = 16) -> None:
        if not 0 <= syndrome_count <= 16 or disc.window_end <= STRIDE_FRAMES:
            raise ValueError("Unsupported CTDB checksum geometry")
        self.disc = disc
        self.position = 0
        self._crc = 0
        self._prefix = {0: 0}
        self._shift = shift_matrix((disc.window_end - STRIDE_FRAMES) * 4)
        self._capture = (
            (0, 2 * STRIDE_FRAMES),
            (disc.window_end - MAX_OFFSET, disc.window_end + MAX_OFFSET),
        )
        self._syndromes = Syndromes(STRIDE_FRAMES * 2, syndrome_count)
        self._pending = bytearray()
        self._first = bytearray()
        self._interior_first = bytearray()
        self._tail = bytearray()
        self._last = b""
        self._invalid_offsets = 0
        self._window: CTDBWindow | None = None
        blocks = disc.window_end // STRIDE_FRAMES - 1
        self._boundary_powers = tuple(
            (power(index), power(-index), power(index * (blocks - 1)))
            for index in range(syndrome_count)
        )

    def update(self, start: int, pcm: bytes, *, observed: bool) -> None:
        """start is a disc-relative address after applying the drive correction."""
        relative = start - self.disc.start_sector * 588
        count = len(pcm) // 4
        if (
            len(pcm) % 4
            or relative != self.position
            or relative + count > self.disc.frames
        ):
            raise ValueError("CTDB audio must be complete frames in disc order")
        end = relative + count
        if not observed and count:
            # An unavailable interval invalidates precisely the shifted windows
            # that intersect it. A fixed bitset avoids retaining arbitrary holes.
            low = max(-MAX_OFFSET, relative - self.disc.window_end + 1)
            high = min(MAX_OFFSET, end - STRIDE_FRAMES - 1)
            if low <= high:
                self._invalid_offsets |= ((1 << (high - low + 1)) - 1) << (
                    low + MAX_OFFSET
                )

        cursor = relative
        for lo, hi in sorted(self._capture):
            lo, hi = max(cursor, lo), min(end, hi)
            if lo >= hi:
                continue
            self._crc = zlib.crc32(
                pcm[(cursor - relative) * 4 : (lo - relative) * 4], self._crc
            )
            self._prefix[lo] = self._crc
            for frame in range(lo, hi):
                index = (frame - relative) * 4
                self._crc = zlib.crc32(pcm[index : index + 4], self._crc)
                self._prefix[frame + 1] = self._crc
            cursor = hi
        self._crc = zlib.crc32(pcm[(cursor - relative) * 4 :], self._crc)

        if relative < STRIDE_FRAMES:
            self._first.extend(pcm[: max(0, min(end, STRIDE_FRAMES) - relative) * 4])
        for first, target in (
            (STRIDE_FRAMES, self._interior_first),
            (self.disc.window_end, self._tail),
        ):
            low, high = max(relative, first), min(end, first + STRIDE_FRAMES)
            if low < high:
                target.extend(pcm[(low - relative) * 4 : (high - relative) * 4])
        lo, hi = max(relative, STRIDE_FRAMES), min(end, self.disc.window_end)
        if lo < hi:
            self._pending.extend(pcm[(lo - relative) * 4 : (hi - relative) * 4])
            block_bytes = STRIDE_FRAMES * 4
            while len(self._pending) >= block_bytes:
                block = bytes(self._pending[:block_bytes])
                del self._pending[:block_bytes]
                self._syndromes.update(block)
                self._last = block
        self.position = end

    def complete_offsets(self) -> tuple[int, ...]:
        """Every offset whose shifted checksum window was fully observed."""
        if self.position != self.disc.frames:
            return ()
        return tuple(
            offset
            for offset in range(-MAX_OFFSET, MAX_OFFSET + 1)
            if not self._invalid_offsets >> (offset + MAX_OFFSET) & 1
        )

    def complete(self, offset: int) -> bool:
        if not -MAX_OFFSET <= offset <= MAX_OFFSET:
            raise ValueError("CTDB offset is outside the supported search window")
        return self.position == self.disc.frames and not (
            self._invalid_offsets >> (offset + MAX_OFFSET) & 1
        )

    def crc(self, offset: int) -> int:
        if not self.complete(offset):
            raise ValueError("CTDB checksum window is incomplete")
        start, end = STRIDE_FRAMES + offset, self.disc.window_end + offset
        return self._prefix[end] ^ apply(self._shift, self._prefix[start])

    def syndrome(self, offset: int) -> tuple[int, ...]:
        return self.column(offset, 0)

    def column(self, offset: int, lane: int) -> tuple[int, ...]:
        """One 16-bit-word lane in the shifted checksum window."""
        if not self.complete(offset):
            raise ValueError("CTDB syndrome window is incomplete")
        if not 0 <= lane < STRIDE_FRAMES * 2:
            raise ValueError("Invalid CTDB word lane")
        return self.window().column(offset, lane)

    def window(self) -> CTDBWindow:
        """The complete window's syndromes, which every read offset shifts."""
        if self.position != self.disc.frames:
            raise ValueError("CTDB syndrome window is incomplete")
        if self._window is None:
            self._window = CTDBWindow(
                self._syndromes,
                before=bytes(self._first),
                first=bytes(self._interior_first),
                last=self._last,
                after=bytes(self._tail),
                powers=self._boundary_powers,
            )
        return self._window
