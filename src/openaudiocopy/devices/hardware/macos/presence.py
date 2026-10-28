"""Check live IORegistry identities directly, without a discovery subprocess."""

import ctypes
import sys

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .registry import RegistryDrive


class MediaPresence:
    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "IOKit requires macOS")
        self._io = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        self._io.IORegistryEntryIDMatching.argtypes = [ctypes.c_uint64]
        self._io.IORegistryEntryIDMatching.restype = ctypes.c_void_p
        self._io.IOServiceGetMatchingService.argtypes = [
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        self._io.IOServiceGetMatchingService.restype = ctypes.c_uint32
        self._io.IOObjectRelease.argtypes = [ctypes.c_uint32]
        self._io.IOObjectRelease.restype = ctypes.c_int32

    def _active(self, identifier: int) -> bool:
        matching = self._io.IORegistryEntryIDMatching(identifier)
        if not matching:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Cannot create an IORegistry query"
            )
        # Matching consumes the dictionary, including on a failed lookup. An
        # entry-ID match finds only registered, active services, never stale ones.
        service = self._io.IOServiceGetMatchingService(0, matching)
        if not service:
            return False
        try:
            return True
        finally:
            self._io.IOObjectRelease(service)

    def check(self, drive: RegistryDrive, cancel: CancellationToken) -> None:
        cancel.check()
        if not drive.identifier.startswith("macos:") or drive.generation is None:
            raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Missing registry ID")
        identifiers = (drive.identifier.removeprefix("macos:"), drive.generation)
        if any(not text.isascii() or not text.isdecimal() for text in identifiers):
            raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Invalid registry ID")
        device, media = (int(text) for text in identifiers)
        if not all(0 < value < 1 << 64 for value in (device, media)):
            raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Invalid registry ID")

        if not self._active(device):
            raise DeviceError(DeviceErrorCode.DISCONNECTED, "Optical drive removed")
        cancel.check()
        if not self._active(media):
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "CD removed or replaced")
        cancel.check()
