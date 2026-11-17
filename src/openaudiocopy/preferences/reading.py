"""Typed reading choices shared by extraction, setup and drive detection."""

from openaudiocopy.core.models.drive_speed import CD_RATE_KBPS, SpeedSettings

from .model import Preferences


def read_speed(settings: Preferences) -> SpeedSettings:
    selection = str(settings.get("drive/offset/speed"))
    rate = None
    if selection != "actual":
        rate = int(selection.removesuffix("x")) * CD_RATE_KBPS
    return SpeedSettings(
        requested_kbps=rate,
        spin_up=bool(settings.get("drive/read/spin_up")),
        reduce_speed=bool(settings.get("drive/offset/reduce_speed")),
    )
