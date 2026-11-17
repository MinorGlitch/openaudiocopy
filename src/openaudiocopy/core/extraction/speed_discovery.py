"""Bounded, session-local read-speed probing before recovery starts."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.drive_speed import CD_RATE_KBPS, validate_rate

MAX_PROBES = 16
PROBE_SECONDS = 8.0


@dataclass(frozen=True, slots=True)
class SpeedChoices:
    rates: tuple[int, ...]
    detail: str = ""


def probe_requests(ceiling: int) -> tuple[int, ...]:
    """Nominal candidates, never claims that these values are supported."""
    validate_rate(ceiling)
    step = CD_RATE_KBPS if ceiling <= 6 * CD_RATE_KBPS else 2 * CD_RATE_KBPS
    values = {ceiling, ceiling - step}
    values.update(ceiling // divisor for divisor in (2, 4, 8))
    values.update(multiplier * CD_RATE_KBPS for multiplier in (1, 2, 4, 8))
    return tuple(
        sorted((rate for rate in values if 1 <= rate <= ceiling), reverse=True)
    )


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
