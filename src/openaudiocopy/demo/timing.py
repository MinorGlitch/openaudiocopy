"""Deterministic optical-read timing, independent of audio and recovery decisions."""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.drive_speed import CD_RATE_KBPS
from openaudiocopy.core.models.units import SECTORS_PER_SECOND


@dataclass(slots=True)
class ReadTiming:
    end: int | None = None

    def wait(
        self,
        start: int,
        count: int,
        speed_kbps: int,
        cancel: CancellationToken,
        *,
        cached: bool,
        fast: bool,
    ) -> None:
        if fast:
            # Keep single-sector cache probes observable in automated tests.
            if count == 1:
                cancel.wait(0.0001 if cached else 0.008)
        elif cached:
            cancel.wait(0.0001)
        else:
            # Nominal CD speed governs rotation. Small commands and repositioning
            # add latency, so measured extraction throughput can be lower.
            transfer = count * CD_RATE_KBPS / (SECTORS_PER_SECOND * speed_kbps)
            latency = 0.001
            if count == 1 or self.end != start:
                latency = 0.008
            cancel.wait(transfer + latency)

        if not cached:
            self.end = start + count

    def read_error(self, cancel: CancellationToken, *, fast: bool) -> None:
        # A failed command also spends time trying to obtain the sector inside
        # the drive. This is a repeatable simulation, not a measured drive timeout.
        if not fast:
            cancel.wait(0.25)
