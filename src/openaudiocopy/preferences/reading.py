"""Typed reading choices shared by extraction, setup and drive detection."""

from openaudiocopy.core.models.drive_speed import SpeedSettings

from .model import Preferences


def read_speed(settings: Preferences) -> SpeedSettings:
    rate = settings.get("drive/offset/speed_kbps")
    if type(rate) is not int:
        raise TypeError("Expected a read rate in kB/s")

    return SpeedSettings(
        requested_kbps=rate or None,
        spin_up=bool(settings.get("drive/read/spin_up")),
        reduce_speed=bool(settings.get("drive/offset/reduce_speed")),
    )
