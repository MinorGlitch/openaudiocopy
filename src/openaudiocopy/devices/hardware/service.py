"""Discovery and loading share one lock per hardware device, across refreshes."""

import hashlib
import sys
from threading import Lock

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .contracts import DeviceListing, HardwareBackend
from .drive import HardwareDrive
from .toc import decode_toc


def platform_backend() -> HardwareBackend:
    if sys.platform == "darwin":
        from .macos.backend import MacOSBackend

        return MacOSBackend()

    if sys.platform == "linux":
        from .linux.backend import LinuxBackend

        return LinuxBackend()

    if sys.platform == "win32":
        from .windows.backend import WindowsBackend

        return WindowsBackend()

    raise DeviceError(
        DeviceErrorCode.UNSUPPORTED,
        f"A native drive adapter for {sys.platform} has not been implemented yet",
    )


class HardwareService:
    def __init__(self, backend: HardwareBackend | None = None) -> None:
        self._backend = backend
        self._locks: dict[str, Lock] = {}
        self._guard = Lock()

    @property
    def backend(self) -> HardwareBackend:
        with self._guard:
            if self._backend is None:
                self._backend = platform_backend()

            return self._backend

    def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
        cancel.check()
        devices = self.backend.discover(cancel)
        cancel.check()
        identifiers = [device.info.identifier for device in devices]
        if len(identifiers) != len(set(identifiers)):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid hardware discovery result"
            )

        return devices

    def load(self, identifier: str, cancel: CancellationToken) -> HardwareDrive:
        cancel.check()
        backend = self.backend
        with self._guard:
            lock = self._locks.setdefault(identifier, Lock())

        if not lock.acquire(blocking=False):
            raise DeviceError(
                DeviceErrorCode.BUSY, "This drive already has an active session"
            )

        try:
            connection = backend.connect(identifier, cancel)
            try:
                hardware_identity = connection.identity(cancel)
                if (
                    hardware_identity is not None
                    and hardware_identity.device_id != identifier
                ):
                    raise DeviceError(
                        DeviceErrorCode.INVALID_RESPONSE,
                        "Hardware identity belongs to another device",
                    )
                snapshot = connection.media(cancel)
                if not snapshot.generation or connection.info.identifier != identifier:
                    raise DeviceError(
                        DeviceErrorCode.INVALID_RESPONSE, "Invalid media identity"
                    )

                identity = hashlib.sha256(
                    f"{identifier}\0{snapshot.generation}".encode()
                ).hexdigest()
                prefix = "virtual" if connection.info.virtual else "hardware"
                layout = decode_toc(snapshot.toc, f"{prefix}:{identity}")
                if connection.media(cancel) != snapshot:
                    raise DeviceError(
                        DeviceErrorCode.MEDIA_CHANGED,
                        "Media changed while loading the TOC",
                    )

                cancel.check()
                return HardwareDrive(
                    connection.info,
                    layout,
                    snapshot,
                    backend,
                    lock,
                    connection.info,
                    hardware_identity,
                )
            finally:
                connection.close()
        finally:
            lock.release()
