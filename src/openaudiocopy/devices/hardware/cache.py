"""Own cache-clearing geometry and bounded session-local read evidence."""

from collections import deque
from dataclasses import dataclass
from enum import StrEnum
from math import isfinite

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.edges import edge_regions
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from .capabilities import CacheMethod, CacheRule

CACHE_HISTORY_LIMIT = 64


class CacheRetry(StrEnum):
    SMALLER_PACKET = "smaller packet"
    DISTANT_WINDOW = "distant window"
    DEFERRED_MEDIUM_ERROR = "deferred medium error"


class CacheDirection(StrEnum):
    BEFORE = "before"
    AFTER = "after"


@dataclass(frozen=True, slots=True)
class SectorRead:
    start: SectorAddress
    count: SectorCount

    @property
    def end(self) -> int:
        return self.start + self.count

    def overlaps(self, other: SectorRead) -> bool:
        return self.start < other.end and other.start < self.end

    def contains(self, other: SectorRead) -> bool:
        return self.start <= other.start and other.end <= self.end


@dataclass(frozen=True, slots=True)
class CacheReadTiming:
    read: SectorRead
    seconds: float


@dataclass(frozen=True, slots=True)
class _ReadCost:
    read: SectorRead
    seconds_per_sector: float
    observed: int


@dataclass(frozen=True, slots=True)
class CachePlan:
    window: SectorRead | None
    reads: tuple[SectorRead, ...]
    known_readable: bool
    estimated_seconds: float | None


def audio_regions(layout: DiscLayout) -> tuple[SectorRead, ...]:
    return tuple(
        SectorRead(start, SectorCount(end - start))
        for start, end in layout.audio_regions()
    )


def _subtract(
    regions: tuple[SectorRead, ...], excluded: tuple[SectorRead, ...]
) -> tuple[SectorRead, ...]:
    for read in excluded:
        remaining = []
        for region in regions:
            if not region.overlaps(read):
                remaining.append(region)
                continue
            if region.start < read.start:
                remaining.append(
                    SectorRead(region.start, SectorCount(read.start - region.start))
                )
            if read.end < region.end:
                remaining.append(
                    SectorRead(
                        SectorAddress(read.end), SectorCount(region.end - read.end)
                    )
                )
        regions = tuple(remaining)
    return regions


def _intersections(
    regions: tuple[SectorRead, ...], allowed: tuple[SectorRead, ...]
) -> tuple[SectorRead, ...]:
    result = []
    for region in regions:
        for bound in allowed:
            start = max(region.start, bound.start)
            end = min(region.end, bound.end)
            if start < end:
                result.append(SectorRead(start, SectorCount(end - start)))
    return tuple(result)


def _nearest_windows(
    regions: tuple[SectorRead, ...],
    target: SectorRead,
    rule: CacheRule,
    direction: CacheDirection | None,
) -> tuple[SectorRead, ...]:
    before = target.start - rule.read_ahead_sectors
    after = target.end + rule.read_ahead_sectors
    preceding = []
    following = []
    for region in regions:
        start = max(region.start, after)
        if (
            direction != CacheDirection.BEFORE
            and start + rule.eviction_sectors <= region.end
        ):
            following.append(start)
        end = min(region.end, before)
        if (
            direction != CacheDirection.AFTER
            and end - rule.eviction_sectors >= region.start
        ):
            preceding.append(end - rule.eviction_sectors)

    windows = []
    if preceding:
        windows.append(SectorRead(SectorAddress(max(preceding)), rule.eviction_sectors))
    if following:
        windows.append(SectorRead(SectorAddress(min(following)), rule.eviction_sectors))
    return tuple(windows)


class CachePlanner:
    """Choose where to clear the cache, from remembered readable areas.

    Only completed, validated clearing sequences contribute readable coverage.
    Adjacent/overlapping coverage merges, so moving reads cannot crowd out an
    older usable window with many nearly identical recent windows. New/extended
    ranges are most recent; the oldest disjoint ranges are dropped at the bound.
    Whether a read needs clearing at all is the read history's decision; a plan
    that is made must be executed in full.
    """

    def __init__(self) -> None:
        self._failures: deque[tuple[SectorRead, CacheRetry]] = deque(
            maxlen=CACHE_HISTORY_LIMIT
        )
        self._readable: tuple[SectorRead, ...] = ()
        self._costs: tuple[_ReadCost, ...] = ()
        self._entry_seconds: float | None = None
        self._observation = 0

    @property
    def failures(self) -> tuple[SectorRead, ...]:
        return tuple(read for read, _ in self._failures)

    @property
    def readable_ranges(self) -> tuple[SectorRead, ...]:
        return self._readable

    def reset_timing(self) -> None:
        """A speed change invalidates costs, not observed readability or failures."""
        self._costs = ()
        self._entry_seconds = None

    def estimated_seconds(self, window: SectorRead) -> float | None:
        """Estimate only fully measured coverage; unobserved audio is not free."""
        covered = 0
        seconds = 0.0
        for cost in self._costs:
            count = min(window.end, cost.read.end) - max(window.start, cost.read.start)
            if count > 0:
                covered += count
                seconds += count * cost.seconds_per_sector
        return seconds if covered == window.count else None

    def _exclude_costs(self, read: SectorRead) -> None:
        self._costs = tuple(
            _ReadCost(part, cost.seconds_per_sector, cost.observed)
            for cost in self._costs
            for part in _subtract((cost.read,), (read,))
        )

    def _bound_costs(self) -> None:
        costs = sorted(self._costs, key=lambda cost: cost.read.start)
        while len(costs) > CACHE_HISTORY_LIMIT:
            adjacent = [
                index
                for index in range(len(costs) - 1)
                if costs[index].read.end == costs[index + 1].read.start
            ]
            if not adjacent:
                oldest = min(range(len(costs)), key=lambda i: costs[i].observed)
                costs.pop(oldest)
                continue
            index = min(
                adjacent,
                key=lambda i: abs(
                    costs[i].seconds_per_sector - costs[i + 1].seconds_per_sector
                ),
            )
            left, right = costs[index : index + 2]
            # Coarsening must not make a slow subrange look faster. Never bridge
            # unknown gaps, and merge similar neighbors before sharp boundaries.
            costs[index : index + 2] = [
                _ReadCost(
                    SectorRead(
                        left.read.start, SectorCount(right.read.end - left.read.start)
                    ),
                    max(left.seconds_per_sector, right.seconds_per_sector),
                    max(left.observed, right.observed),
                )
            ]
        self._costs = tuple(costs)

    def _record_timing(
        self, window: SectorRead, timings: tuple[CacheReadTiming, ...]
    ) -> None:
        # Costs describe an entire validated sequence, never a successful prefix.
        # Reject incomplete/invalid metadata without changing read acceptance.
        position = window.start
        for timing in timings:
            if (
                timing.read.start != position
                or timing.read.count < 1
                or not window.contains(timing.read)
                or not isfinite(timing.seconds)
                or timing.seconds <= 0
            ):
                return
            position = timing.read.end
        if position != window.end:
            return

        self._observation += 1
        self._entry_seconds = (
            min(self._entry_seconds, timings[0].seconds)
            if self._entry_seconds is not None
            else timings[0].seconds
        )
        for timing in timings:
            self._exclude_costs(timing.read)
            self._costs += (
                _ReadCost(
                    timing.read,
                    timing.seconds / timing.read.count,
                    self._observation,
                ),
            )
            self._bound_costs()

    def _timed_windows(
        self,
        regions: tuple[SectorRead, ...],
        target: SectorRead,
        rule: CacheRule,
        direction: CacheDirection | None,
    ) -> tuple[SectorRead, ...]:
        # For a piecewise-constant cost map, a minimum lies at a boundary or one
        # window-length before it. Only retained, already read audio is searched.
        boundaries = {
            point for cost in self._costs for point in (cost.read.start, cost.read.end)
        }
        windows = set()
        for region in _intersections(self._readable, regions):
            for side in (CacheDirection.BEFORE, CacheDirection.AFTER):
                if direction is not None and side != direction:
                    continue
                lo, hi = region.start, region.end
                if side == CacheDirection.BEFORE:
                    hi = min(hi, target.start - rule.read_ahead_sectors)
                else:
                    lo = max(lo, target.end + rule.read_ahead_sectors)
                last = hi - rule.eviction_sectors
                if last < lo:
                    continue
                starts = {lo, last}
                starts.update(
                    max(lo, min(last, point - offset))
                    for point in boundaries
                    for offset in (0, rule.eviction_sectors)
                    if lo <= point <= hi
                )
                windows.update(
                    SectorRead(SectorAddress(start), rule.eviction_sectors)
                    for start in starts
                )
        return tuple(sorted(windows, key=lambda window: window.start))

    def failed(
        self, read: SectorRead, *, retry: CacheRetry = CacheRetry.SMALLER_PACKET
    ) -> None:
        self._exclude_costs(read)
        self._bound_costs()
        self._failures.append((read, retry))
        self._readable = _subtract(self._readable, (read,))[:CACHE_HISTORY_LIMIT]

    def _local_retries_failed(self, window: SectorRead) -> bool:
        packet_sizes = set()
        for failed, retry in self._failures:
            if window.overlaps(failed):
                if retry == CacheRetry.DISTANT_WINDOW:
                    return True
                if retry == CacheRetry.DEFERRED_MEDIUM_ERROR and window.contains(
                    failed
                ):
                    packet_sizes.add(failed.count)
        return len(packet_sizes) >= 2

    def completed(
        self, window: SectorRead, timings: tuple[CacheReadTiming, ...]
    ) -> None:
        self._record_timing(window, timings)
        start, end = window.start, window.end
        remaining = []
        for region in self._readable:
            if region.start <= end and start <= region.end:
                start, end = min(start, region.start), max(end, region.end)
            else:
                remaining.append(region)
        merged = SectorRead(start, SectorCount(end - start))
        # Smaller packets may succeed through an earlier failed transfer. Keep
        # that transfer's local size restriction; success is not proof that the
        # validated maximum transfer size now works there again.
        self._readable = _subtract((merged, *remaining), self.failures)[
            :CACHE_HISTORY_LIMIT
        ]

    def plan(
        self,
        layout: DiscLayout,
        target: SectorRead,
        rule: CacheRule,
        maximum: SectorCount,
        *,
        allow_edges: bool = False,
        direction: CacheDirection | None = None,
    ) -> CachePlan:
        if (
            type(target.start) is not int
            or type(target.count) is not int
            or target.count < 1
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Invalid cache target range"
            )
        target_regions = edge_regions(layout) if allow_edges else layout.audio_regions()
        if not any(
            lo <= target.start and target.end <= hi for lo, hi in target_regions
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Cache target is outside known audio"
            )
        if type(maximum) is not int or maximum < 1:
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Invalid cache request limit"
            )
        if direction not in (None, CacheDirection.BEFORE, CacheDirection.AFTER):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Invalid cache read direction"
            )
        if rule.method == CacheMethod.UNCACHED:
            return CachePlan(
                window=None, reads=(), known_readable=False, estimated_seconds=None
            )

        maximum = SectorCount(
            min(maximum, rule.max_read_sectors, rule.eviction_sectors)
        )
        # Only a failed single-sector command excludes audio completely. Larger
        # failed transfers can still be attempted with bounded smaller packets.
        failures = self.failures
        blocked = tuple(read for read in failures if read.count == 1)
        regions = _subtract(audio_regions(layout), blocked)
        nearest = _nearest_windows(regions, target, rule, direction)
        if not nearest:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "No safe audio window can satisfy this drive's cache-displacement rule",
            )

        # Keep normal short seeks on healthy audio. Around failures, consider the
        # nearest complete window on either side within retained readable areas.
        # This adds at most two candidates, not an unbounded search of the disc.
        affected = any(
            window.overlaps(failed) for window in nearest for failed in failures
        )
        known = ()
        if affected:
            known = _nearest_windows(
                _intersections(self._readable, regions), target, rule, direction
            )
        candidates = dict.fromkeys((*nearest, *known))
        plans = []
        for window in candidates:
            packet = maximum
            for failed in failures:
                if window.overlaps(failed):
                    packet = min(packet, max(1, failed.count // 2))
            plans.append((window, packet))

        if not known and all(self._local_retries_failed(window) for window in nearest):
            # Both local choices can lie in the same damaged passage on a cold
            # start. Try a distant window before spending the region's remaining
            # attempts shrinking transfers there. Keep the reduced packet size
            # in case the failures reflect a transfer limit rather than location.
            packet = max(size for _, size in plans)
            for region in sorted(audio_regions(layout), key=lambda r: -r.count):
                last = region.end - rule.eviction_sectors
                if last < region.start:
                    continue
                for start in ((region.start + last) // 2, region.start, last):
                    distant = SectorRead(SectorAddress(start), rule.eviction_sectors)
                    if distant in _nearest_windows(
                        (distant,), target, rule, direction
                    ) and not any(distant.overlaps(failed) for failed in failures):
                        return self._plan_window(distant, packet, False)
        # A window that ends where the target begins lets the drive read on
        # into the target without seeking. One after it is the fallback.
        window, packet = min(
            plans,
            key=lambda plan: (
                -plan[1],
                plan[0] not in known,
                plan[0].start > target.start,
                abs(plan[0].start - target.start),
            ),
        )
        estimate = self.estimated_seconds(window)
        if estimate is not None and self._entry_seconds:
            # Pay the fastest observed entry-command cost for relocation. Slow
            # sectors must not inflate the estimated seek overhead forever.
            # This discourages small timing differences, not a seek-time bound.
            entry = self._entry_seconds
            alternatives = []
            for alternative in self._timed_windows(regions, target, rule, direction):
                if any(alternative.overlaps(failed) for failed in failures):
                    continue
                cost = self.estimated_seconds(alternative)
                if cost is not None and cost + entry < estimate:
                    alternatives.append(
                        (
                            cost,
                            abs(alternative.start - target.start),
                            alternative.start,
                            alternative,
                        )
                    )
            if alternatives:
                estimate, _, _, window = min(alternatives)
                packet = maximum

        known_readable = any(region.contains(window) for region in self._readable)
        return self._plan_window(window, packet, known_readable, estimate)

    @staticmethod
    def _plan_window(
        window: SectorRead,
        packet: int,
        known_readable: bool,
        estimate: float | None = None,
    ) -> CachePlan:
        reads = tuple(
            SectorRead(
                SectorAddress(position), SectorCount(min(packet, window.end - position))
            )
            for position in range(window.start, window.end, packet)
        )
        return CachePlan(
            window=window,
            reads=reads,
            known_readable=known_readable,
            estimated_seconds=estimate,
        )
