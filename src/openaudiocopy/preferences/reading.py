"""Typed reading choices shared by extraction, setup and drive detection."""

from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.read_command import (
    AudioReading,
    ReadCommand,
    ReadMethod,
    chosen_method,
)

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


def audio_reading(settings: SettingsSource) -> AudioReading:
    """The read command and sample layout a drive's settings choose."""
    command = ReadCommand(str(settings.get("drive/read/command")))
    detected = str(settings.get("drive/read/method"))
    return AudioReading(
        method=chosen_method(command, ReadMethod(detected) if detected else None),
        big_endian=bool(settings.get("drive/read/big_endian")),
        swap_channels=bool(settings.get("drive/read/swap_channels")),
    )
