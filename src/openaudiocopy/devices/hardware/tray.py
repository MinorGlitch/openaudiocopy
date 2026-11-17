"""Native tray movement with an insertion check immediately before eject."""

from typing import Protocol, runtime_checkable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .interfaces import HardwareConnection, MediaGeneration


@runtime_checkable
class TrayMechanism(Protocol):
    def set_tray(self, opened: bool, cancel: CancellationToken) -> None: ...


def move_tray(
    connection: HardwareConnection,
    cancel: CancellationToken,
    *,
    opened: bool,
    generation: str | None,
) -> None:
    try:
        cancel.check()
        if generation is not None:
            if isinstance(connection, MediaGeneration):
                current = connection.media_generation(cancel)
            else:
                current = connection.media(cancel).generation
            if current != generation:
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "CD was removed or replaced"
                )
        if not isinstance(connection, TrayMechanism):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Tray control is unavailable"
            )
        connection.set_tray(opened, cancel)
    finally:
        connection.close()
