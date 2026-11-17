"""Checked tray movement after the recorder and read-back sessions have closed."""

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.writing.devices import WriteCompletionAction
from openaudiocopy.devices.hardware.interfaces import TrayBackend
from openaudiocopy.devices.hardware.service import HardwareService


class WriterTray:
    def __init__(self, hardware: HardwareService) -> None:
        self.hardware = hardware

    def finish(
        self,
        identifier: str,
        generation: str,
        action: WriteCompletionAction,
        cancel: CancellationToken,
    ) -> None:
        if action == WriteCompletionAction.LEAVE:
            return
        backend = self.hardware.backend
        if not isinstance(backend, TrayBackend):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Tray control is unavailable"
            )

        with self.hardware.reserve(identifier, cancel):
            backend.set_tray(identifier, cancel, opened=True, generation=generation)
            if action == WriteCompletionAction.RELOAD:
                # The checked eject removed this insertion. Retain drive ownership
                # through closing; there is no inserted-medium token to compare.
                backend.set_tray(identifier, cancel, opened=False, generation=None)
