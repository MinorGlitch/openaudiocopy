"""Use DiscRecording for normal unmount/eject and empty-drive tray closing."""

import ctypes
import sys
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .presence import MediaPresence
from .registry import RegistryDrive


class TrayApi:
    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "DiscRecording requires macOS"
            )
        self.io = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
        self.cf = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
        )
        self.dr = ctypes.CDLL(
            "/System/Library/Frameworks/DiscRecording.framework/DiscRecording"
        )
        self.io.IORegistryEntryIDMatching.argtypes = [ctypes.c_uint64]
        self.io.IORegistryEntryIDMatching.restype = ctypes.c_void_p
        self.io.IOServiceGetMatchingService.argtypes = [
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        self.io.IOServiceGetMatchingService.restype = ctypes.c_uint32
        self.io.IORegistryEntryGetPath.argtypes = [
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_void_p,
        ]
        self.io.IORegistryEntryGetPath.restype = ctypes.c_int32
        self.io.IOObjectRelease.argtypes = [ctypes.c_uint32]
        self.io.IOObjectRelease.restype = ctypes.c_int32
        self.cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
        ]
        self.cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self.cf.CFRelease.argtypes = [ctypes.c_void_p]
        self.cf.CFRelease.restype = None
        self.dr.DRDeviceCopyDeviceForIORegistryEntryPath.argtypes = [ctypes.c_void_p]
        self.dr.DRDeviceCopyDeviceForIORegistryEntryPath.restype = ctypes.c_void_p
        for name in ("DRDeviceEjectMedia", "DRDeviceCloseTray"):
            method = getattr(self.dr, name)
            method.argtypes = [ctypes.c_void_p]
            method.restype = ctypes.c_int32

    def move(
        self,
        identifier: int,
        opened: bool,
        cancel: CancellationToken,
        check_media: Callable[[], None] | None = None,
    ) -> None:
        cancel.check()
        matching = self.io.IORegistryEntryIDMatching(identifier)
        if not matching:
            raise DeviceError(DeviceErrorCode.READ_FAILED, "Cannot query optical drive")
        service = self.io.IOServiceGetMatchingService(0, matching)
        if not service:
            raise DeviceError(
                DeviceErrorCode.DISCONNECTED, "Optical drive disconnected"
            )
        try:
            path = ctypes.create_string_buffer(512)  # io_string_t
            if self.io.IORegistryEntryGetPath(service, b"IOService", path):
                raise DeviceError(
                    DeviceErrorCode.READ_FAILED, "Cannot locate optical drive"
                )
            text = self.cf.CFStringCreateWithCString(None, path.value, 0x08000100)
            if not text:
                raise DeviceError(
                    DeviceErrorCode.READ_FAILED, "Cannot create device path"
                )
            try:
                device = self.dr.DRDeviceCopyDeviceForIORegistryEntryPath(text)
            finally:
                self.cf.CFRelease(text)
            if not device:
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "Tray control is unavailable"
                )
            try:
                cancel.check()
                if check_media is not None:
                    check_media()
                operation = (
                    self.dr.DRDeviceEjectMedia if opened else self.dr.DRDeviceCloseTray
                )
                status = operation(device)
                if status:
                    action = "eject the CD" if opened else "close the tray"
                    raise DeviceError(
                        DeviceErrorCode.READ_FAILED,
                        f"macOS could not {action} (status {status}). "
                        "The drive may be in use or lack this feature.",
                    )
            finally:
                self.cf.CFRelease(device)
        finally:
            self.io.IOObjectRelease(service)
        cancel.check()


def move_tray(drive: RegistryDrive, opened: bool, cancel: CancellationToken) -> None:
    prefix, separator, number = drive.identifier.partition(":")
    if (
        prefix != "macos"
        or not separator
        or not number.isascii()
        or not number.isdecimal()
    ):
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Invalid optical drive ID")
    identifier = int(number)
    if not 0 < identifier < 1 << 64:
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Invalid optical drive ID")
    check_media = None
    if opened and drive.generation is not None:
        presence = MediaPresence()

        def check_media() -> None:
            presence.check(drive, cancel)

    TrayApi().move(identifier, opened, cancel, check_media)
