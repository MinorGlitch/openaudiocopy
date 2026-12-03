"""Typed reading choices shared by extraction, setup and drive detection."""

from openaudiocopy.core.models.drive_speed import SpeedSettings

from .model import SettingsSource

AUTOMATIC_SPEED = 0
# EAC's "Current": leave the drive at the speed it already has.
CURRENT_SPEED = -1


def read_speed(settings: SettingsSource) -> SpeedSettings:
    rate = settings.get("drive/offset/speed_kbps")
    if type(rate) is not int:
        raise TypeError("Expected a read rate in kB/s")

    return SpeedSettings(
        requested_kbps=rate if rate > 0 else None,
        spin_up=bool(settings.get("drive/read/spin_up")),
        reduce_speed=bool(settings.get("drive/offset/reduce_speed")),
        keep_current=rate == CURRENT_SPEED,
    )
