"""The read rates the drive can be set to, found before the read tests."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.speed_discovery import discover_speeds
from openaudiocopy.core.models.drive_speed import SpeedReason

from .model import SelectableSpeeds


def find_selectable_speeds(
    control: DriveControl,
    cancel: CancellationToken,
    clock: Callable[[], float],
) -> SelectableSpeeds | None:
    """Probe from the automatic mode and return to it for the read tests.

    None means the drive's speed could not be set or read back.
    """
    selected = control.set_speed(None, SpeedReason.SELECTED, cancel)
    if not selected.command_accepted or selected.reported_kbps is None:
        return None

    def probe(rate: int, token: CancellationToken) -> int | None:
        return control.set_speed(rate, SpeedReason.DISCOVERY, token).reported_kbps

    try:
        choices = discover_speeds(selected.reported_kbps, probe, cancel, clock=clock)
    finally:
        control.set_speed(None, SpeedReason.SELECTED, CancellationToken())

    return SelectableSpeeds(choices.rates, choices.detail)
