"""Hold a removable-media lock for the optical part of an extraction."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import (
    DeviceError,
    DeviceErrorCode,
    ReadSession,
    TrayLockSession,
)


class ExtractionTray:
    def __init__(self, session: ReadSession, notice: Callable[[str], None]) -> None:
        self.session = session
        self.notice = notice
        self._attempted = False

    def lock(self, cancel: CancellationToken) -> None:
        if not isinstance(self.session, TrayLockSession):
            self.notice("Drive tray locking is unavailable.")
            return

        # Cancellation can arrive after the native command took effect. Cleanup
        # must still run when that command did not return normally.
        self._attempted = True
        try:
            self.session.set_tray_locked(True, cancel)
        except DeviceError as error:
            if error.code == DeviceErrorCode.UNSUPPORTED:
                self._attempted = False
                self.notice("Drive tray locking is unavailable.")
            else:
                raise

    def release(self) -> bool:
        if not self._attempted or not isinstance(self.session, TrayLockSession):
            return True

        try:
            self.session.set_tray_locked(False, CancellationToken())
        except DeviceError as error:
            self.notice(f"Could not release the drive tray lock: {error}")
            return False
        self._attempted = False
        return True
