"""Vary command boundaries without changing the requested audio interval."""

from dataclasses import dataclass

from openaudiocopy.core.devices import ReadRequest
from openaudiocopy.core.models.units import SectorAddress, SectorCount

VARIATION_SECTORS = 2
LEADING_CONTEXT_SECTORS = 2
TRAILING_CONTEXT_SECTORS = 1


@dataclass(frozen=True, slots=True)
class ReadWindows:
    available_start: SectorAddress
    available_end: SectorAddress
    maximum: SectorCount
    align: bool

    @property
    def left_guard(self) -> int:
        return LEADING_CONTEXT_SECTORS if self.align else 0

    @property
    def payload_limit(self) -> int:
        room = self.maximum - (3 if self.align else 0)
        return max(1, room - VARIATION_SECTORS) if room > 0 else 0

    def block_size(self, start: SectorAddress, remaining: int) -> SectorCount:
        # Confine restricted command edges to small blocks at audio boundaries.
        near_boundary = (
            start - self.left_guard < self.available_start + VARIATION_SECTORS
        )
        amount = min(remaining, 1 if near_boundary else self.payload_limit)
        tail = self.available_end - (1 if self.align else 0) - VARIATION_SECTORS
        amount = min(amount, max(1, tail - start))

        return SectorCount(amount)

    def for_block(
        self, start: SectorAddress, count: SectorCount
    ) -> tuple[ReadRequest, ...]:
        first = max(self.available_start, start - self.left_guard)
        following = TRAILING_CONTEXT_SECTORS if self.align else 0
        end = min(self.available_end, start + count + following)
        return self._vary(first, end)

    def needs_smaller_guarded_read(self, count: SectorCount) -> bool:
        context = LEADING_CONTEXT_SECTORS + TRAILING_CONTEXT_SECTORS + VARIATION_SECTORS
        return not self.align and count > 1 and count + context > self.maximum

    def for_recovery(
        self, start: SectorAddress, count: SectorCount
    ) -> tuple[ReadRequest, ...]:
        ordinary = self.for_block(start, count)
        if self.align or start + count == self.available_end:
            return ordinary

        # Keep the existing translated starts near the audio boundary. Recovery
        # needs surrounding samples for ordering even on an accurate-stream drive.
        variation = min(VARIATION_SECTORS, start - self.available_start)
        leading = min(
            LEADING_CONTEXT_SECTORS,
            start - self.available_start - variation,
        )
        first = start - leading
        end = min(self.available_end, start + count + TRAILING_CONTEXT_SECTORS)
        if end - first > self.maximum:
            return ordinary

        guarded = self._vary(first, end)
        if len({window.start for window in guarded}) < len(
            {window.start for window in ordinary}
        ) or len({window.start + window.count for window in guarded}) < len(
            {window.start + window.count for window in ordinary}
        ):
            # Large requests keep their normal geometry until ordinary bounded
            # subdivision makes room. Do not trade away command variation.
            return ordinary
        return guarded

    def _vary(self, first: int, end: int) -> tuple[ReadRequest, ...]:
        room = min(VARIATION_SECTORS, self.maximum - (end - first))
        # Translate the whole window so both edges move. Merely extending its
        # prefix would leave command-end errors at a fixed source position.
        windows = tuple(
            ReadRequest(
                SectorAddress(first - extra),
                SectorCount(
                    min(self.available_end, end + room - extra) - first + extra
                ),
            )
            for extra in range(room + 1)
            if first - extra >= self.available_start
        )

        if len(windows) == 1:
            # Length variation can still expose size-dependent faults, but
            # cannot substitute for varied starts at an audio boundary.
            windows = tuple(
                ReadRequest(SectorAddress(first), SectorCount(last - first))
                for last in range(min(self.available_end, end + room), end - 1, -1)
            )

        return windows
