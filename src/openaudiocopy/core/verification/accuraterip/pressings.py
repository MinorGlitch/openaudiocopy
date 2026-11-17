"""Full-window v1 checksums at bounded comparison offsets, without retaining PCM."""

import struct
from array import array
from dataclasses import dataclass, field

from openaudiocopy_kernels import accuraterip_sums

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.models.verification import PressingMatch, PressingSearch
from openaudiocopy.core.pcm.accuraterip import MASK32

from .records import TrackRecord

SEARCH_RADIUS = 2939


def search_range(window: SampleRange, radius: int = SEARCH_RADIUS) -> SampleRange:
    return SampleRange(
        SampleFramePosition(window.start - radius),
        SampleFramePosition(window.end + radius),
    )


@dataclass(slots=True)
class _Prefixes:
    start: int
    end: int
    sums: array = field(default_factory=lambda: array("I"))
    weighted: array = field(default_factory=lambda: array("I"))
    missing: array = field(default_factory=lambda: array("I"))

    def append(self, total: int, weighted: int, missing: int) -> None:
        self.sums.append(total & MASK32)
        self.weighted.append(weighted & MASK32)
        self.missing.append(missing)


class PressingChecksums:
    """Retain prefix sums only within the search radius of each window endpoint.

    Weights are relative to the original track start, including first-track
    trimming. Unread or padded samples invalidate every window containing them.
    Memory depends on the search radius, not track duration.
    """

    def __init__(
        self,
        track_start: int,
        window: SampleRange,
        *,
        radius: int = SEARCH_RADIUS,
    ) -> None:
        if not 0 < radius <= SEARCH_RADIUS or window.frames <= 0:
            raise ValueError("Invalid AccurateRip pressing search geometry")

        self.track_start = track_start
        self.window = window
        self.radius = radius
        self.extent = search_range(window, radius)
        self.position: int = self.extent.start
        self._sum = 0
        self._weighted = 0
        self._missing = 0
        left = _Prefixes(window.start - radius, window.start + radius)
        right = _Prefixes(window.end - radius, window.end + radius)
        self._captures = (
            (_Prefixes(left.start, right.end),)
            if right.start <= left.end
            else (left, right)
        )
        self._sealed = False

    def update(self, start: int, pcm: bytes, *, observed: bool = True) -> None:
        if self._sealed or len(pcm) % 4:
            raise ValueError("Pressing checksums require ordered whole-frame audio")
        first = max(start, self.extent.start)
        last = min(start + len(pcm) // 4, self.extent.end)
        if first >= last:
            return
        if first < self.position:
            raise ValueError("Pressing checksum audio overlaps previous input")

        self._advance(first, None, 0, False)
        self._advance(last, pcm, first - start, observed)

    def _advance(self, end: int, pcm: bytes | None, first: int, observed: bool) -> None:
        origin = self.position
        cursor = origin
        for capture in self._captures:
            low, high = max(cursor, capture.start), min(end, capture.end)
            if low > high:
                continue
            self._bulk(low - cursor, pcm, first + cursor - origin, observed)
            if not capture.sums:
                capture.append(self._sum, self._weighted, self._missing)
            samples = (
                struct.iter_unpack(
                    "<I", pcm[(first + low - origin) * 4 : (first + high - origin) * 4]
                )
                if pcm is not None
                else ((0,) for _ in range(high - low))
            )
            for (value,) in samples:
                self._sum = (self._sum + value) & MASK32
                self._weighted = (self._weighted + (self.position + 1) * value) & MASK32
                self._missing += not observed
                self.position += 1
                capture.append(self._sum, self._weighted, self._missing)
            cursor = high
        self._bulk(end - cursor, pcm, first + cursor - origin, observed)

    def _bulk(self, count: int, pcm: bytes | None, first: int, observed: bool) -> None:
        if not count:
            return
        if pcm is not None:
            total, weighted = accuraterip_sums(pcm, first=first, count=count)
            self._sum = (self._sum + total) & MASK32
            self._weighted = (
                self._weighted + weighted + self.position * total
            ) & MASK32
        if not observed:
            self._missing += count
        self.position += count

    def _prefix(self, position: int) -> tuple[int, int, int]:
        for capture in self._captures:
            if capture.start <= position <= capture.end:
                index = position - capture.start
                return (
                    capture.sums[index],
                    capture.weighted[index],
                    capture.missing[index],
                )
        raise ValueError("Position lies outside the retained checksum boundaries")

    def checksum(self, offset: int) -> int | None:
        if not -self.radius <= offset <= self.radius:
            raise ValueError("Pressing offset is outside the supported search window")
        if not self._sealed:
            self._advance(self.extent.end, None, 0, False)
            self._sealed = True
        before = self._prefix(self.window.start + offset)
        after = self._prefix(self.window.end + offset)
        if after[2] != before[2]:
            return None

        total = (after[0] - before[0]) & MASK32
        return (after[1] - before[1] - (self.track_start + offset) * total) & MASK32

    def match(
        self, records: tuple[TrackRecord, ...], cancel: CancellationToken
    ) -> PressingSearch:
        cancel.check()
        references: dict[int, int] = {}
        for record in records:
            if record.confidence > 0 and record.checksum != 0:
                references[record.checksum] = max(
                    references.get(record.checksum, 0), record.confidence
                )

        matches = []
        checked = 0
        for offset in range(-self.radius, self.radius + 1):
            if offset % 128 == 0:
                cancel.check()
            if offset == 0:
                continue
            crc = self.checksum(offset)
            if crc is not None:
                checked += 1
                if crc in references:
                    matches.append(
                        PressingMatch(
                            offset_frames=offset,
                            checksum=crc,
                            confidence=references[crc],
                        )
                    )

        cancel.check()
        return PressingSearch(
            radius=self.radius,
            checked_offsets=checked,
            matches=tuple(matches),
        )
