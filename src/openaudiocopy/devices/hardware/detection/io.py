"""Bounded experiments use the same locked, validated hardware session as extraction."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount

from ..cache import CacheDirection, CachePlanner, SectorRead, audio_regions
from ..capabilities import CacheRule
from ..drive import HardwareSession
from .model import DetectionProgress

# The cache tests clear the cache with reads on either side of a test position.
# The usual window and its read-ahead margin reach this far from it.
SURROUNDING_SECTORS = 640


class InconclusiveDetection(Exception):
    pass


class UnreadableProbe(InconclusiveDetection):
    """A settled test read failed, so another test location may be tried."""


def _probe_candidates(region: SectorRead) -> tuple[tuple[int, ...], ...]:
    # The outer position keeps its surroundings inside the audio. Close to the
    # lead-out a USB DVD writer sometimes reread a sector it held in its cache,
    # so no cache rule could pass there and the cache test ran out of time.
    preferred = (
        region.start + 4,
        region.start + region.count // 2,
        region.end - 1 - SURROUNDING_SECTORS,
    )
    quarters = ((1, 2, 3), (1, 3), (3, 2, 1))
    zones = []
    for index, (target, parts) in enumerate(zip(preferred, quarters, strict=True)):
        start = region.start + region.count * index // 3
        end = region.start + region.count * (index + 1) // 3
        target = min(end - 1, max(start, target))
        # Sample the full zone after a failed edge read. Fixed distances can
        # leave every fallback inside one damaged final track on a long disc.
        positions = dict.fromkeys(
            (target, *(start + (end - start) * part // 4 for part in parts))
        )
        zones.append(tuple(positions))
    return tuple(zones)


@dataclass(frozen=True, slots=True)
class Observation:
    pcm: bytes
    flags: bytes | None
    seconds: float


class Samples:
    def __init__(
        self,
        session: HardwareSession,
        cancel: CancellationToken,
        maximum: SectorCount,
        *,
        clock: Callable[[], float] = time.monotonic,
        progress: Callable[[DetectionProgress], None] | None = None,
    ) -> None:
        self.session = session
        self.cancel = cancel
        self.maximum = maximum
        self.clock = clock
        self.started = clock()
        self.deadline = self.started + 600
        self.stage_deadline = self.deadline
        self.commands = 0
        self.sectors = 0
        self.progress = progress
        self.phase = ""
        self._last_report = self.started
        self._probe_targets: dict[bool, tuple[int, ...]] = {}
        # Each candidate's surroundings are read once in a detection run. The
        # value says whether the drive reported no C2 error in them.
        self._readable_surroundings: dict[int, bool] = {}
        self._unreadable_surroundings: dict[int, str] = {}
        # Whether the surroundings are read with C2 pointers; None until a
        # readable position has shown it.
        self._surroundings_c2: bool | None = None
        # A transport can refuse a command size it advertises. The size is
        # halved until one read has shown what the transport delivers.
        self._surrounding_read_sectors = int(maximum)
        self._surrounding_read_shown = False

    def begin(self, phase: str, *, seconds: float = 60) -> None:
        self.phase = phase
        self.stage_deadline = min(self.deadline, self.clock() + seconds)
        self._report(force=True)

    def _report(self, *, force: bool = False) -> None:
        now = self.clock()
        if self.progress is not None and (force or now - self._last_report >= 0.25):
            self._last_report = now
            self.progress(
                DetectionProgress(self.phase, self.commands, now - self.started)
            )

    def check_budget(self, count: int = 0) -> None:
        self.cancel.check()
        if (
            self.clock() >= self.stage_deadline
            or self.commands >= 12000
            or self.sectors + count > 500000
        ):
            raise InconclusiveDetection("Detection reached its time or read budget")

    def read(self, start: int, count: int = 1, *, c2: bool = False) -> Observation:
        self.check_budget(count)
        self.commands += 1
        self.sectors += count
        try:
            block = self.session.read(
                SectorAddress(start), SectorCount(count), self.cancel, c2=c2
            )
        except DeviceError as error:
            if error.code in (DeviceErrorCode.READ_FAILED, DeviceErrorCode.TIMEOUT):
                raise UnreadableProbe(str(error)) from error
            raise
        finally:
            self._report()
        self.cancel.check()
        return Observation(block.pcm, block.c2_masks, self.session.read_seconds)

    def probe_targets(self, *, c2: bool = False) -> tuple[int, ...]:
        """Select locations with readable surroundings once per read format."""
        self.check_budget()
        if c2 in self._probe_targets:
            return self._probe_targets[c2]

        region = max(audio_regions(self.session.layout), key=lambda item: item.count)
        if region.count < 3:
            raise InconclusiveDetection("Not enough audio for three test positions")

        selected = []
        for zone, candidates in enumerate(_probe_candidates(region), start=1):
            last_error = ""
            with_c2_errors: int | None = None
            for position in candidates:
                try:
                    clean = self._read_surroundings(position, region)
                    self.read(position, c2=c2)
                except UnreadableProbe as error:
                    last_error = str(error)
                    continue
                if clean:
                    selected.append(position)
                    break
                if with_c2_errors is None:
                    with_c2_errors = position
            else:
                if with_c2_errors is None:
                    raise UnreadableProbe(
                        f"No readable test position in disc zone {zone}: {last_error}"
                    )
                # Pointers that flag sound audio everywhere must not leave the
                # drive untestable, so a readable position still serves.
                selected.append(with_c2_errors)

        # Retain exactly these positions through all rates and final validation.
        # A later failure must not silently substitute a different timing sample.
        self._probe_targets[c2] = tuple(selected)
        return self._probe_targets[c2]

    def _reads_c2(self, position: int) -> bool:
        """Decide once, at a readable position, whether C2 pointers arrive."""
        if self._surroundings_c2 is None:
            try:
                self._surroundings_c2 = self.read(position, c2=True).flags is not None
            except UnreadableProbe:
                # Damage, or a drive that fails C2 commands: a PCM read of the
                # same sector tells them apart and raises when it is damage.
                self.read(position)
                self._surroundings_c2 = False
            except DeviceError as error:
                if error.code != DeviceErrorCode.UNSUPPORTED:
                    raise
                self._surroundings_c2 = False

        return self._surroundings_c2

    def _read_surroundings(self, position: int, region: SectorRead) -> bool:
        """Read the audio around a test position and return whether it is clean.

        One readable sector says little on a damaged disc: the reads that
        clear the cache land beside it, and one of them failing later costs
        the test of a whole speed. A failing passage can also read without
        an error once and fail the next time, so the drive's C2 pointers are
        read along when it returns them: clean means it reported no error.
        """
        if position in self._readable_surroundings:
            return self._readable_surroundings[position]
        if position in self._unreadable_surroundings:
            raise UnreadableProbe(self._unreadable_surroundings[position])

        try:
            c2 = self._reads_c2(position)
        except UnreadableProbe as error:
            self._unreadable_surroundings[position] = str(error)
            raise

        clean = True
        offset = max(region.start, position - SURROUNDING_SECTORS)
        end = min(region.end, position + SURROUNDING_SECTORS)
        while offset < end:
            count = min(self._surrounding_read_sectors, end - offset)
            try:
                observation = self.read(offset, count, c2=c2)
            except UnreadableProbe as error:
                if self._surrounding_read_shown or count == 1:
                    self._unreadable_surroundings[position] = str(error)
                    raise
                self._surrounding_read_sectors = count // 2
                continue
            except DeviceError as error:
                # Some adapters reject a transfer length as an illegal request.
                refused_size = error.code == DeviceErrorCode.UNSUPPORTED
                if not refused_size or self._surrounding_read_shown or count == 1:
                    raise
                self._surrounding_read_sectors = count // 2
                continue
            self._surrounding_read_shown = True
            if observation.flags is not None and any(observation.flags):
                clean = False
            offset += count

        self._readable_surroundings[position] = clean
        return clean

    def independent(
        self,
        start: int,
        count: int,
        rule: CacheRule,
        *,
        c2: bool = False,
        direction: CacheDirection | None = None,
    ) -> Observation:
        self.displace(start, count, rule, direction=direction)
        return self.read(start, count, c2=c2)

    def displace(
        self,
        start: int,
        count: int,
        rule: CacheRule,
        *,
        direction: CacheDirection | None = None,
    ) -> None:
        for window in (
            CachePlanner()
            .plan(
                self.session.layout,
                SectorRead(SectorAddress(start), SectorCount(count)),
                rule,
                self.maximum,
                direction=direction,
            )
            .reads
        ):
            # Match the extraction executor: displacement always uses PCM-only
            # commands, even when the target acquisition requests C2 pointers.
            self.read(window.start, window.count)
