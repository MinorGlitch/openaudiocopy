"""Vary command boundaries without changing the requested audio interval."""

from dataclasses import dataclass

from openaudiocopy.core.models.units import SectorAddress, SectorCount

VARIATION_SECTORS = 2


@dataclass(frozen=True, slots=True)
class ReadWindow:
    start: SectorAddress
    count: SectorCount


@dataclass(frozen=True, slots=True)
class ReadWindows:
    available_start: SectorAddress
    available_end: SectorAddress
    maximum: SectorCount
    align: bool

    @property
    def left_guard(self) -> int:
        return 2 if self.align else 0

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
    ) -> tuple[ReadWindow, ...]:
        first = max(self.available_start, start - self.left_guard)
        end = min(self.available_end, start + count + (1 if self.align else 0))
        room = min(VARIATION_SECTORS, self.maximum - (end - first))
        # Translate the whole window so both edges move. Merely extending its
        # prefix would leave command-end errors at a fixed source position.
        windows = tuple(
            ReadWindow(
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
                ReadWindow(SectorAddress(first), SectorCount(last - first))
                for last in range(min(self.available_end, end + room), end - 1, -1)
            )

        return windows
