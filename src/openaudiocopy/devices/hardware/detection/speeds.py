"""One cache-clearing rule checked across the drive's confirmed read rates."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.extraction.drive_control import OPTIONAL_FAILURES, DriveControl
from openaudiocopy.core.extraction.speed_discovery import discover_speeds
from openaudiocopy.core.models.drive_speed import SpeedReason
from openaudiocopy.core.models.units import SectorCount

from ..capabilities import MAX_DISPLACEMENT_SECTORS
from .cache import detect_cache, fit_cache_packet, validate_cache_rule
from .io import InconclusiveDetection, Samples
from .model import CacheDetection, Finding, Outcome


@dataclass(frozen=True, slots=True)
class DetectionSpeeds:
    rates: tuple[int, ...] = ()
    automatic: bool = False
    detail: str = ""


def prepare_speeds(
    control: DriveControl,
    cancel: CancellationToken,
    clock: Callable[[], float],
) -> DetectionSpeeds:
    selected = control.set_speed(None, SpeedReason.SELECTED, cancel)
    if not selected.command_accepted:
        return DetectionSpeeds(
            detail="Speed control was unavailable; tested the current rate"
        )
    if selected.reported_kbps is None:
        return DetectionSpeeds(
            automatic=True,
            detail="Automatic speed selected; reported rate was unavailable",
        )

    def probe(rate: int, token: CancellationToken) -> int | None:
        return control.set_speed(rate, SpeedReason.DISCOVERY, token).reported_kbps

    try:
        choices = discover_speeds(selected.reported_kbps, probe, cancel, clock=clock)
        # Spend the cache-test budget on usable recovery reductions first.
        # Numeric maximum remains a separate request and must earn its own checks.
        reductions = tuple(
            rate for rate in reversed(choices.rates) if rate < selected.reported_kbps
        )
        remaining = tuple(
            rate for rate in choices.rates if rate >= selected.reported_kbps
        )
        prepared = DetectionSpeeds(
            rates=(*reductions, *remaining), automatic=True, detail=choices.detail
        )
    finally:
        restored = control.set_speed(None, SpeedReason.SELECTED, CancellationToken())

    if not restored.command_accepted:
        raise InconclusiveDetection(
            "Automatic speed could not be restored after probing"
        )
    return prepared


def detect_cache_at_current_speed(
    samples: Samples,
    choices: DetectionSpeeds,
    *,
    c2: bool = False,
) -> CacheDetection:
    """Establish the current mode before spending reads on additional rates."""
    result = detect_cache(samples, c2=c2)
    reason = result.caching.reason
    if choices.detail:
        reason += " " + choices.detail + "."
    return replace(
        result,
        caching=replace(result.caching, reason=reason),
        rule=replace(result.rule, tested_speeds=(None,) if choices.automatic else ())
        if result.rule is not None
        else None,
    )


def validate_cache_speeds(
    samples: Samples,
    control: DriveControl,
    choices: DetectionSpeeds,
    result: CacheDetection,
    *,
    c2: bool = False,
) -> CacheDetection:
    """Extend a measured baseline only after the basic capability checks."""
    if not choices.rates or result.rule is None:
        return result

    def select(rate: int | None) -> None:
        samples.check_budget()
        selected = control.set_speed(rate, SpeedReason.DISCOVERY, samples.cancel)
        if not selected.command_accepted or (
            rate is not None and selected.reported_kbps != rate
        ):
            raise InconclusiveDetection(
                "A previously tested read speed could not be selected"
            )

    rule = result.rule
    tested: list[int | None] = [None]
    validation_observations = 0
    incomplete = ""
    try:
        for rate in choices.rates:
            select(rate)
            observations = validate_cache_rule(samples, rule, c2=c2)
            if observations is not None:
                tested.append(rate)
                validation_observations += observations
                continue

            # A larger window changes its physical placement too. Only replace
            # the working rule after the exact new window passes at every rate.
            candidate = rule
            fitted = fit_cache_packet(samples, rule, c2=c2)
            if fitted.max_read_sectors < rule.max_read_sectors:
                for previous in (*tested, rate):
                    select(previous)
                    observations = validate_cache_rule(samples, fitted, c2=c2)
                    if observations is None:
                        break
                    validation_observations += observations
                else:
                    rule = fitted
                    tested.append(rate)
                    continue
                candidate = fitted

            for _ in range(3):
                if candidate.eviction_sectors >= MAX_DISPLACEMENT_SECTORS:
                    raise InconclusiveDetection(
                        "Cache clearing reached its maximum window"
                    )
                minimum = replace(
                    candidate,
                    eviction_sectors=SectorCount(
                        min(MAX_DISPLACEMENT_SECTORS, 2 * candidate.eviction_sectors)
                    ),
                )
                expanded = detect_cache(samples, c2=c2, minimum=minimum)
                if expanded.rule is None:
                    raise InconclusiveDetection(
                        "Further read speeds could not be checked: "
                        + expanded.caching.reason
                    )
                candidate = expanded.rule
                checked = True
                for previous in (*tested, rate):
                    select(previous)
                    observations = validate_cache_rule(samples, candidate, c2=c2)
                    if observations is None:
                        checked = False
                        break
                    validation_observations += observations
                if checked:
                    rule = candidate
                    tested.append(rate)
                    break
            else:
                raise InconclusiveDetection(
                    "A larger cache-clearing window did not pass at all retained speeds"
                )
    except InconclusiveDetection as error:
        incomplete = str(error)
    except DeviceError as error:
        if error.code not in OPTIONAL_FAILURES:
            raise
        incomplete = f"Further cache-speed tests stopped: {error}"
    finally:
        # Later alignment/C2 comparisons use the common Automatic mode. Do not
        # leave them at a trial rate excluded from the retained rule's scope.
        restored = control.set_speed(None, SpeedReason.SELECTED, CancellationToken())
        if not restored.command_accepted:
            raise InconclusiveDetection(
                "The tested Automatic mode could not be restored"
            )

    rates = ", ".join(
        str(rate) for rate in sorted(rate for rate in tested if rate is not None)
    )
    detail = "Cache clearing passed at Automatic"
    if rates:
        detail += f" and {rates} kB/s"
    detail += "."
    if incomplete:
        detail += " " + incomplete + "."
    if choices.detail:
        detail += " " + choices.detail + "."
    return CacheDetection(
        Finding(
            Outcome.YES,
            result.caching.reason + " " + detail,
            result.caching.observations + validation_observations,
        ),
        replace(
            rule,
            tested_speeds=(None, *sorted(rate for rate in tested if rate is not None)),
        ),
    )
