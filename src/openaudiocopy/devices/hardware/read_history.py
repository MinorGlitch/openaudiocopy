"""Tell from a session's own commands whether a read can come from the cache.

A displacement rule says that reading a measured number of consecutive audio
sectors evicts what the drive held before. Ordinary reading does that as well
as a clearing window does. The history therefore records every audio command
of a session, and a read needs an explicit clearing window only when no such
stretch of reading lies between it and the last command that returned the same
audio.
"""

from bisect import bisect_right
from collections import deque
from dataclasses import dataclass

from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .cache import SectorRead
from .capabilities import CacheRule

# Only the latest stretches can lie after the command a read is compared with.
REMEMBERED_STRETCHES = 8


@dataclass(slots=True)
class _Stretch:
    """Commands that read forward through adjoining or overlapping audio."""

    first_ordinal: int
    last_ordinal: int
    start: int
    end: int
    # Where its latest command began; the next one must begin after it.
    last_start: int

    def continued_by(self, read: SectorRead) -> bool:
        return self.last_start < read.start <= self.end < read.end


@dataclass(frozen=True, slots=True)
class _Returned:
    """Sectors whose audio the caller last received from one command."""

    start: int
    end: int
    ordinal: int
    command_end: int


class ReadHistory:
    def __init__(self, rule: CacheRule) -> None:
        self._eviction = rule.eviction_sectors
        self._read_ahead = rule.read_ahead_sectors

        self._ordinal = 0
        self._current: _Stretch | None = None
        self._evicting: deque[_Stretch] = deque(maxlen=REMEMBERED_STRETCHES)
        # Disjoint and ordered by sector.
        self._returned: list[_Returned] = []
        # Until a stretch has evicted it, the cache can hold audio that some
        # earlier session returned.
        self._holds_earlier_audio = True

    def completed(self, read: SectorRead, *, returned: bool) -> None:
        """Record a command that succeeded; clearing reads return no audio."""
        self._ordinal += 1

        stretch = self._current
        if stretch is not None and stretch.continued_by(read):
            stretch.end = read.end
            stretch.last_start = read.start
            stretch.last_ordinal = self._ordinal
        else:
            self._close_stretch()
            stretch = _Stretch(
                first_ordinal=self._ordinal,
                last_ordinal=self._ordinal,
                start=read.start,
                end=read.end,
                last_start=read.start,
            )
            self._current = stretch
        if stretch.end - stretch.start >= self._eviction:
            self._holds_earlier_audio = False

        if returned:
            self._mark_returned(read)

    def interrupted(self) -> None:
        """Forget the stretch in progress: what the drive read since is unknown."""
        self._close_stretch()

    def needs_clearing(self, target: SectorRead) -> bool:
        """Return whether the drive could answer a read from audio it returned."""
        if self._holds_earlier_audio:
            return True

        # A command that reads on from the one before repeats that command's
        # last sectors by design. Only the audio it adds has to be new.
        added = target
        stretch = self._current
        if stretch is not None and stretch.continued_by(target):
            added = SectorRead(
                SectorAddress(stretch.end), SectorCount(target.end - stretch.end)
            )

        latest = self._latest_return(added)
        if latest is None:
            return False

        for stretch in (*self._evicting, self._current):
            if stretch is None or stretch.last_ordinal <= latest.ordinal:
                continue

            begin = stretch.start
            if stretch.first_ordinal <= latest.ordinal:
                # Only what the stretch read after that command counts.
                begin = latest.command_end
            if self._sectors_apart(begin, stretch.end, target) >= self._eviction:
                return False

        return True

    def _sectors_apart(self, begin: int, end: int, target: SectorRead) -> int:
        """Count the longest part of a stretch clear of the target's read-ahead."""
        before = min(end, target.start - self._read_ahead) - begin
        after = end - max(begin, target.end + self._read_ahead)
        return max(before, after, 0)

    def _close_stretch(self) -> None:
        stretch = self._current
        if stretch is not None and stretch.end - stretch.start >= self._eviction:
            self._evicting.append(stretch)
        self._current = None

    def _latest_return(self, read: SectorRead) -> _Returned | None:
        index = bisect_right(self._returned, read.start, key=lambda item: item.end)
        latest = None

        for item in self._returned[index:]:
            if item.start >= read.end:
                break
            if latest is None or item.ordinal > latest.ordinal:
                latest = item

        return latest

    def _mark_returned(self, read: SectorRead) -> None:
        first = bisect_right(self._returned, read.start, key=lambda item: item.end)
        last = first
        while last < len(self._returned) and self._returned[last].start < read.end:
            last += 1

        replacement = []
        if first < last and self._returned[first].start < read.start:
            earlier = self._returned[first]
            replacement.append(
                _Returned(
                    start=earlier.start,
                    end=read.start,
                    ordinal=earlier.ordinal,
                    command_end=earlier.command_end,
                )
            )
        replacement.append(
            _Returned(
                start=read.start,
                end=read.end,
                ordinal=self._ordinal,
                command_end=read.end,
            )
        )
        if first < last and self._returned[last - 1].end > read.end:
            later = self._returned[last - 1]
            replacement.append(
                _Returned(
                    start=read.end,
                    end=later.end,
                    ordinal=later.ordinal,
                    command_end=later.command_end,
                )
            )

        self._returned[first:last] = replacement
