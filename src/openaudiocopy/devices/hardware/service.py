"""Discovery and loading share one lock per hardware device, across refreshes."""

import hashlib
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from threading import Lock

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .capabilities import HardwareIdentity
from .drive import HardwareDrive
from .interfaces import (
    DeviceListing,
    HardwareBackend,
    IdentityBackend,
    MediaGeneration,
    TrayBackend,
)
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
        backend = self.backend
        # Native discovery may query readiness. It must not open a second
        # handle beside an owned extraction, playback or tray operation.
        with self.reserve_all(cancel):
            devices = backend.discover(cancel)
        cancel.check()
        identifiers = [device.info.identifier for device in devices]
        if len(identifiers) != len(set(identifiers)):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid hardware discovery result"
            )

        return devices

    @contextmanager
    def reserve_all(self, cancel: CancellationToken) -> Iterator[None]:
        cancel.check()
        with self._guard, ExitStack() as locks:
            for lock in self._locks.values():
                if not lock.acquire(blocking=False):
                    raise DeviceError(
                        DeviceErrorCode.BUSY, "A drive has an active session"
                    )
                locks.callback(lock.release)
            yield

    def close_tray(self, identifier: str, cancel: CancellationToken) -> None:
        self._move_tray(identifier, cancel, opened=False)

    @contextmanager
    def reserve(self, identifier: str, cancel: CancellationToken) -> Iterator[None]:
        """Share recorder ownership with reading, tray control and discovery."""
        cancel.check()
        with self._guard:
            lock = self._locks.setdefault(identifier, Lock())
        if not lock.acquire(blocking=False):
            raise DeviceError(DeviceErrorCode.BUSY, "This drive has an active session")
        try:
            cancel.check()
            yield
        finally:
            lock.release()

    def eject(self, identifier: str, cancel: CancellationToken) -> None:
        """Manual eject also works for discs whose TOC cannot be loaded."""
        self._move_tray(identifier, cancel, opened=True)

    def _move_tray(
        self, identifier: str, cancel: CancellationToken, *, opened: bool
    ) -> None:
        cancel.check()
        backend = self.backend
        if not isinstance(backend, TrayBackend):
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Tray control is unavailable"
            )
        with self._guard:
            lock = self._locks.setdefault(identifier, Lock())
        if not lock.acquire(blocking=False):
            raise DeviceError(DeviceErrorCode.BUSY, "This drive has an active session")
        try:
            backend.set_tray(identifier, cancel, opened=opened, generation=None)
        finally:
            lock.release()

    def identity(
        self, identifier: str, cancel: CancellationToken
    ) -> HardwareIdentity | None:
        """Inspect a drive without requiring a readable disc or TOC."""
        cancel.check()
        backend = self.backend
        with self._guard:
            lock = self._locks.setdefault(identifier, Lock())
        if not lock.acquire(blocking=False):
            raise DeviceError(DeviceErrorCode.BUSY, "This drive has an active session")
        try:
            if isinstance(backend, IdentityBackend):
                identity = backend.drive_identity(identifier, cancel)
                if identity is not None and identity.device_id != identifier:
                    raise DeviceError(
                        DeviceErrorCode.INVALID_RESPONSE, "Drive identity changed"
                    )
                cancel.check()
                return identity
            connection = backend.connect(identifier, cancel)
            try:
                identity = connection.identity(cancel)
                if connection.info.identifier != identifier or (
                    identity is not None and identity.device_id != identifier
                ):
                    raise DeviceError(
                        DeviceErrorCode.INVALID_RESPONSE, "Drive identity changed"
                    )
                cancel.check()
                return identity
            finally:
                connection.close()
        finally:
            lock.release()

    def load(
        self,
        identifier: str,
        cancel: CancellationToken,
        *,
        current: HardwareDrive | None = None,
    ) -> HardwareDrive:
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
                if (
                    current is not None
                    and current._backend is backend
                    and current._lock is lock
                    and current.identity == hardware_identity
                    and current._native_info == connection.info
                    and isinstance(connection, MediaGeneration)
                    and connection.media_generation(cancel)
                    == current._snapshot.generation
                ):
                    return current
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

                if (
                    current is not None
                    and current._backend is backend
                    and current._lock is lock
                    and current.identity == hardware_identity
                    and current._native_info == connection.info
                    and current._snapshot == snapshot
                ):
                    return current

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
