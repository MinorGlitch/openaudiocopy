"""Bounded, session-local read-speed probing before recovery starts."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.drive_speed import CD_RATE_KBPS, validate_rate

# A 72x drive needs 72 requests and one confirmation for each of its rates.
MAX_PROBES = 96
PROBE_SECONDS = 15.0


@dataclass(frozen=True, slots=True)
class SpeedChoices:
    rates: tuple[int, ...]
    detail: str = ""


def probe_requests(ceiling: int) -> tuple[int, ...]:
    """Every whole multiple of the CD rate up to the ceiling, lowest first.

    A drive answers a rate it does not have with a neighbouring one. Requests
    one multiple apart therefore reach each of its rates, whichever way it
    rounds. The lowest come first, so that the rates recovery slows down to
    are known when a limit ends the probing. These are requests, never claims
    that the values are supported.
    """
    validate_rate(ceiling)
    return (*range(CD_RATE_KBPS, ceiling, CD_RATE_KBPS), ceiling)


def discover_speeds(
    ceiling: int,
    change: Callable[[int, CancellationToken], int | None],
    cancel: CancellationToken,
    *,
    clock: Callable[[], float] = time.monotonic,
    candidates: tuple[int, ...] | None = None,
) -> SpeedChoices:
    """Retain only rates that can be selected and read back at their exact value.

    A rounded response supplies another candidate. It is confirmed by requesting
    that reported value directly, rather than treating the nominal probe as a
    supported setting. The owner restores its selected setting in cleanup.
    """
    deadline = clock() + PROBE_SECONDS
    rates: set[int] = set()
    probes = 0

    def available() -> bool:
        cancel.check()
        return probes < MAX_PROBES and clock() < deadline

    requests = probe_requests(ceiling) if candidates is None else candidates
    for requested in requests:
        validate_rate(requested)
        if requested > ceiling:
            continue
        if requested in rates:
            continue
        if not available():
            return SpeedChoices(
                tuple(sorted(rates)), "Read-speed probing reached its limit"
            )

        reported = change(requested, cancel)
        probes += 1
        if reported is None:
            return SpeedChoices(
                tuple(sorted(rates)), "Read speeds could not be confirmed"
            )
        if reported > ceiling:
            continue
        if candidates is not None and reported not in candidates:
            continue
        if reported != requested and reported not in rates:
            if not available():
                return SpeedChoices(
                    tuple(sorted(rates)), "Read-speed probing reached its limit"
                )
            confirmed = change(reported, cancel)
            probes += 1
            if confirmed != reported:
                continue
        rates.add(reported)

    detail = "" if rates else "Read speeds could not be confirmed"
    return SpeedChoices(tuple(sorted(rates)), detail)
