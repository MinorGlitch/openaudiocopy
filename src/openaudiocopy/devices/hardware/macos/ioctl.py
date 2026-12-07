"""64-bit Darwin CD ioctl ABI; request layouts are checked against SDK headers."""

import ctypes
import errno
import os
import sys
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.drive_speed import DriveSpeed, validate_rate
from openaudiocopy.core.models.read_command import DEFAULT_METHOD, ReadMethod
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount

from ..audio import validate_audio_size
from ..mmc_audio import sector_chunks
from ..mmc_metadata import (
    read_cd_text,
    validate_catalog,
    validate_isrc,
    validate_track,
)
from ..read_commands import (
    ANY_SECTOR,
    C2_POINTERS,
    CD_DA,
    USER_DATA,
    WHOLE_SECTOR,
)
from ..toc import MAX_TOC_BYTES


class ReadRequest(ctypes.Structure):
    _fields_ = [
        ("offset", ctypes.c_uint64),
        ("sector_area", ctypes.c_uint8),
        ("sector_type", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 10),
        ("buffer_length", ctypes.c_uint32),
        ("buffer", ctypes.c_uint64),
    ]


class TocRequest(ctypes.Structure):
    _fields_ = [
        ("format", ctypes.c_uint8),
        ("as_time", ctypes.c_uint8),
        ("reserved_first", ctypes.c_uint8 * 5),
        ("session", ctypes.c_uint8),
        ("reserved_second", ctypes.c_uint8 * 6),
        ("buffer_length", ctypes.c_uint16),
        ("buffer", ctypes.c_uint64),
    ]


class IsrcRequest(ctypes.Structure):
    _fields_ = [
        ("isrc", ctypes.c_uint8 * 13),
        ("track", ctypes.c_uint8),
        ("reserved", ctypes.c_uint8 * 2),
    ]


class CatalogRequest(ctypes.Structure):
    _fields_ = [
        ("catalog", ctypes.c_uint8 * 14),
        ("reserved", ctypes.c_uint8 * 2),
    ]


READ_CD = 0xC0206460
READ_TOC = 0xC0186464
READ_ISRC = 0xC0106461
READ_CATALOG = 0xC0106462
GET_SPEED = 0x40026463
SET_SPEED = 0x80026463
SUBCHANNEL_BYTES = 96
SUBCHANNEL_AREA = 0x01
FULL_SECTOR_AREA = 0xF8
UNKNOWN_SECTOR_TYPE = 0
# The kernel builds READ CD from a sector type and the selected sector areas,
# which are READ CD's own fields, so the MMC methods map onto them directly.
METHOD_SECTORS = {
    ReadMethod.MMC_1: (CD_DA, USER_DATA),
    ReadMethod.MMC_2: (ANY_SECTOR, USER_DATA),
    ReadMethod.MMC_3: (CD_DA, WHOLE_SECTOR),
    ReadMethod.MMC_4: (ANY_SECTOR, WHOLE_SECTOR),
}
IoctlCall = Callable[[int, int, bytearray], None]


def _native_ioctl(fd: int, command: int, request: bytearray) -> None:
    if sys.platform == "darwin":
        import fcntl

        fcntl.ioctl(fd, command, request, True)
        return

    raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Darwin ioctls require macOS")


def device_error(error: OSError) -> DeviceError:
    code = {
        errno.EACCES: DeviceErrorCode.PERMISSION_DENIED,
        errno.EPERM: DeviceErrorCode.PERMISSION_DENIED,
        errno.EBUSY: DeviceErrorCode.BUSY,
        errno.ENXIO: DeviceErrorCode.NO_MEDIA,
        errno.ENODEV: DeviceErrorCode.DISCONNECTED,
        errno.ENOENT: DeviceErrorCode.DISCONNECTED,
        errno.ENOTTY: DeviceErrorCode.UNSUPPORTED,
        errno.ENOTSUP: DeviceErrorCode.UNSUPPORTED,
        errno.ETIMEDOUT: DeviceErrorCode.TIMEOUT,
    }.get(error.errno or 0, DeviceErrorCode.READ_FAILED)
    return DeviceError(code, f"Optical device I/O failed: {error.strerror or error}")


class NativeCd:
    def __init__(self, fd: int, call: IoctlCall = _native_ioctl) -> None:
        self._fd = fd
        self._call = call
        self._closed = False
        self._read_method = DEFAULT_METHOD

    @property
    def read_method(self) -> ReadMethod:
        return self._read_method

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        """Read audio with this method from now on; only READ CD is possible."""
        cancel.check()
        if method not in METHOD_SECTORS:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                f"This macOS drive path sends only READ CD and cannot read with "
                f"Read command {method.label}",
            )
        self._read_method = method

    @classmethod
    def open(cls, path: str) -> NativeCd:
        if sys.platform == "darwin":
            if ctypes.sizeof(ctypes.c_void_p) != 8:
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "This adapter requires 64-bit macOS"
                )

            try:
                # The service serializes app sessions. This does not take global
                # ownership of the drive or unmount filesystems used by other apps.
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
                return cls(fd)
            except OSError as error:
                raise device_error(error) from error
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "Darwin device access requires macOS"
        )

    def _invoke(
        self, command: int, payload: bytearray, cancel: CancellationToken
    ) -> None:
        cancel.check()
        if self._closed:
            raise DeviceError(
                DeviceErrorCode.CLOSED, "The native device handle is closed"
            )

        try:
            self._call(self._fd, command, payload)
        except OSError as error:
            # Apple's identifier ioctl maps both a clear validity bit and some
            # command failures to NotFound. That is inconclusive, not absence.
            if command in (READ_ISRC, READ_CATALOG) and error.errno == errno.ENOENT:
                raise DeviceError(
                    DeviceErrorCode.READ_FAILED,
                    "macOS could not establish the disc identifier",
                ) from error
            raise device_error(error) from error

        cancel.check()

    def _transfer(
        self,
        command: int,
        request: ReadRequest | TocRequest,
        cancel: CancellationToken,
    ) -> bytes:
        capacity = int(request.buffer_length)
        buffer = ctypes.create_string_buffer(capacity)
        request.buffer = ctypes.addressof(buffer)
        payload = bytearray(bytes(request))
        self._invoke(command, payload, cancel)
        returned = type(request).from_buffer_copy(payload)
        actual = int(returned.buffer_length)
        if actual > capacity:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Device exceeded the receive buffer"
            )

        return buffer.raw[:actual]

    def toc(self, cancel: CancellationToken) -> bytes:
        request = TocRequest()
        request.format = 2
        request.as_time = 1
        request.buffer_length = MAX_TOC_BYTES
        data = self._transfer(READ_TOC, request, cancel)
        if len(data) < 4:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Missing full TOC header"
            )

        size = int.from_bytes(data[:2], "big") + 2
        if not 4 <= size <= len(data):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid full TOC length"
            )

        # Some drives transfer padding beyond the TOC's declared length.
        # Only the complete declared response belongs to the shared decoder.
        return data[:size]

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        data = bytearray(2)
        self._invoke(GET_SPEED, data, cancel)
        value = int.from_bytes(data, sys.byteorder)
        return DriveSpeed(current_kbps=value if 0 < value < 65535 else None)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        if kbps is not None:
            validate_rate(kbps)
        rate = 0xFFFF if kbps is None else kbps
        self._invoke(SET_SPEED, bytearray(rate.to_bytes(2, sys.byteorder)), cancel)

    def cd_text(self, cancel: CancellationToken) -> bytes:
        def read(size: int, token: CancellationToken) -> bytes:
            request = TocRequest()
            request.format = 5
            request.buffer_length = size
            return self._transfer(READ_TOC, request, token)

        return read_cd_text(read, cancel)

    def catalog(self, cancel: CancellationToken) -> str | None:
        payload = bytearray(bytes(CatalogRequest()))
        self._invoke(READ_CATALOG, payload, cancel)
        return validate_catalog(self._identifier(payload[:14]))

    def isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        validate_track(track_number)
        request = IsrcRequest()
        request.track = track_number
        payload = bytearray(bytes(request))
        self._invoke(READ_ISRC, payload, cancel)
        return validate_isrc(self._identifier(payload[:13]))

    @staticmethod
    def _identifier(data: bytearray) -> str:
        if not data or data[-1] != 0:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "macOS returned an unterminated disc identifier",
            )
        try:
            return data[:-1].decode("ascii")
        except UnicodeError as error:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "macOS returned a non-ASCII disc identifier",
            ) from error

    def audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool = False,
    ) -> bytes:
        if (
            not 0 <= start <= 0xFFFFFFFF
            or not 1 <= count <= 64
            or start + count > 0x100000000
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Invalid native CD audio range"
            )

        return self.edge_audio(start, count, cancel, c2=c2)

    def edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool = False,
    ) -> bytes:
        # User data and the whole sector are both 2352 bytes for audio.
        stride = SECTOR_BYTES + (294 if c2 else 0)
        sector_type, sector_area = METHOD_SECTORS[self._read_method]
        if c2:
            sector_area |= C2_POINTERS
        chunks = []
        for position, amount in sector_chunks(start, count, 64):
            request = ReadRequest()
            # Apple divides the selected-area byte offset into a UInt32 LBA.
            # Wrap the sector address first, not a negative byte offset.
            request.offset = (position & 0xFFFFFFFF) * stride
            request.sector_area = sector_area
            request.sector_type = sector_type
            request.buffer_length = amount * stride
            data = self._transfer(READ_CD, request, cancel)
            validate_audio_size(data, amount * stride)
            chunks.append(data)
        return b"".join(chunks)

    def subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        # Some drives reject subchannel-only READ CD commands. Request all
        # main-channel areas too, which are 2352 bytes for every sector type.
        stride = SECTOR_BYTES + SUBCHANNEL_BYTES
        chunks = []
        for position, amount in sector_chunks(start, count, 64):
            request = ReadRequest()
            # Apple addresses selected-area units, including two's-complement LBA.
            request.offset = (position & 0xFFFFFFFF) * stride
            request.sector_area = FULL_SECTOR_AREA | SUBCHANNEL_AREA
            request.sector_type = UNKNOWN_SECTOR_TYPE
            request.buffer_length = amount * stride
            data = self._transfer(READ_CD, request, cancel)
            if len(data) != amount * stride:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "macOS returned an incomplete subchannel transfer",
                )
            chunks.extend(
                data[offset + SECTOR_BYTES : offset + stride]
                for offset in range(0, len(data), stride)
            )
        return b"".join(chunks)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            os.close(self._fd)
