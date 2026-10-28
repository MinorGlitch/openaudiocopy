"""Linux SG_IO and media-generation ioctls; no recovery or cache assumptions."""

import ctypes
import mmap
import os
import stat
import sys
from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.subchannel import QPosition
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount

from ..mmc_metadata import (
    IDENTIFIER_BYTES,
    decode_identifier,
    identifier_command,
    read_cd_text,
)
from ..mmc_position import position_samples
from ..toc import MAX_TOC_BYTES
from .discovery import LinuxDevice
from .limits import transfer_limit

SG_IO = 0x2285
DRIVE_STATUS = 0x5326
TIMED_MEDIA_CHANGE = 0x5396
GET_DISK_SEQUENCE = 0x80081280
CURRENT_SLOT = 0x7FFFFFFF
SUBCHANNEL_BYTES = 96
IoctlCall = Callable[[int, int, int | bytearray], int]


class SgRequest(ctypes.Structure):
    _fields_ = [
        ("interface_id", ctypes.c_int32),
        ("direction", ctypes.c_int32),
        ("command_length", ctypes.c_uint8),
        ("sense_capacity", ctypes.c_uint8),
        ("iovec_count", ctypes.c_uint16),
        ("data_length", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
        ("command", ctypes.c_void_p),
        ("sense", ctypes.c_void_p),
        ("timeout", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("pack_id", ctypes.c_int32),
        ("user_pointer", ctypes.c_void_p),
        ("status", ctypes.c_uint8),
        ("masked_status", ctypes.c_uint8),
        ("message_status", ctypes.c_uint8),
        ("sense_length", ctypes.c_uint8),
        ("host_status", ctypes.c_uint16),
        ("driver_status", ctypes.c_uint16),
        ("residual", ctypes.c_int32),
        ("duration", ctypes.c_uint32),
        ("info", ctypes.c_uint32),
    ]


def _ioctl(fd: int, command: int, argument: int | bytearray) -> int:
    if sys.platform == "linux":
        import fcntl

        if isinstance(argument, int):
            return fcntl.ioctl(fd, command, argument)

        return fcntl.ioctl(fd, command, argument, True)

    raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Linux ioctls require Linux")


def device_error(error: OSError) -> DeviceError:
    code = {
        13: DeviceErrorCode.PERMISSION_DENIED,
        1: DeviceErrorCode.PERMISSION_DENIED,
        16: DeviceErrorCode.BUSY,
        19: DeviceErrorCode.DISCONNECTED,
        2: DeviceErrorCode.DISCONNECTED,
        6: DeviceErrorCode.NO_MEDIA,
        123: DeviceErrorCode.NO_MEDIA,  # Linux ENOMEDIUM, absent on some hosts.
        25: DeviceErrorCode.UNSUPPORTED,
        38: DeviceErrorCode.UNSUPPORTED,
        95: DeviceErrorCode.UNSUPPORTED,  # Linux EOPNOTSUPP.
        110: DeviceErrorCode.TIMEOUT,
    }.get(error.errno or 0, DeviceErrorCode.READ_FAILED)
    return DeviceError(code, f"Linux optical I/O failed: {error.strerror or error}")


def _scsi_error(sense: bytes) -> DeviceError:
    response = sense[0] & 0x7F if sense else 0
    if response in (0x70, 0x71) and len(sense) >= 14:
        key, asc, ascq = sense[2] & 0xF, sense[12], sense[13]
    elif response in (0x72, 0x73) and len(sense) >= 4:
        key, asc, ascq = sense[1] & 0xF, sense[2], sense[3]
    else:
        return DeviceError(
            DeviceErrorCode.READ_FAILED, "SCSI command failed without usable sense data"
        )

    if asc == 0x3A:
        code = DeviceErrorCode.NO_MEDIA
    elif key == 6:
        code = DeviceErrorCode.MEDIA_CHANGED
    elif key == 5:
        code = DeviceErrorCode.UNSUPPORTED
    else:
        code = DeviceErrorCode.READ_FAILED
    return DeviceError(code, f"SCSI sense {key:02x}/{asc:02x}/{ascq:02x}")


class NativeCd:
    def __init__(
        self,
        fd: int,
        call: IoctlCall = _ioctl,
        closer: Callable[[int], None] = os.close,
        *,
        max_transfer_bytes: int,
    ) -> None:
        if max_transfer_bytes < SECTOR_BYTES:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Adapter transfer limit is smaller than one audio sector",
            )
        self._fd, self._call, self._closer = fd, call, closer
        self._max_transfer_bytes = max_transfer_bytes
        self._closed = False

    @classmethod
    def open(cls, device: LinuxDevice) -> NativeCd:
        if sys.platform == "linux":
            if ctypes.sizeof(ctypes.c_void_p) != 8:
                raise DeviceError(
                    DeviceErrorCode.UNSUPPORTED, "This adapter requires 64-bit Linux"
                )

            try:
                fd = os.open(
                    device.path,
                    os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW,
                )
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISBLK(info.st_mode) or (
                        os.major(info.st_rdev),
                        os.minor(info.st_rdev),
                    ) != (device.major, device.minor):
                        raise DeviceError(
                            DeviceErrorCode.DISCONNECTED,
                            "Optical device node no longer matches discovery",
                        )
                    return cls(fd, max_transfer_bytes=transfer_limit(device.sysfs_path))
                except BaseException:
                    os.close(fd)
                    raise
            except OSError as error:
                raise device_error(error) from error
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "Linux device access requires Linux"
        )

    def _invoke(
        self, command: int, argument: int | bytearray, cancel: CancellationToken
    ) -> int:
        cancel.check()
        if self._closed:
            raise DeviceError(DeviceErrorCode.CLOSED, "Linux optical handle is closed")

        try:
            result = self._call(self._fd, command, argument)
        except OSError as error:
            raise device_error(error) from error
        cancel.check()
        return result

    def cd_text(self, cancel: CancellationToken) -> bytes:
        def read(size: int, token: CancellationToken) -> bytes:
            command = bytearray(10)
            command[0], command[2] = 0x43, 5
            command[7:9] = size.to_bytes(2, "big")
            return self._read_command(bytes(command), size, token)

        return read_cd_text(read, cancel)

    def catalog(self, cancel: CancellationToken) -> str | None:
        data = self._read_command(identifier_command(), IDENTIFIER_BYTES, cancel)
        return decode_identifier(data)

    def isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        data = self._read_command(
            identifier_command(track_number), IDENTIFIER_BYTES, cancel
        )
        return decode_identifier(data, track=track_number)

    def generation(self, cancel: CancellationToken) -> str:
        if self._invoke(DRIVE_STATUS, CURRENT_SLOT, cancel) != 4:
            raise DeviceError(
                DeviceErrorCode.NO_MEDIA, "No ready CD media in the drive"
            )

        # The timed ioctl polls media events and retains a timestamp even if
        # another program consumes CDROM_MEDIA_CHANGED. Disk sequence adds a
        # kernel-assigned identity across device reattachment and media changes.
        timed = bytearray(16)
        self._invoke(TIMED_MEDIA_CHANGE, timed, cancel)
        sequence = bytearray(8)
        self._invoke(GET_DISK_SEQUENCE, sequence, cancel)
        timestamp = int.from_bytes(timed[:8], sys.byteorder, signed=True)
        number = int.from_bytes(sequence, sys.byteorder)
        if number == 0:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Kernel returned an invalid disk sequence",
            )
        return f"{number}:{timestamp}"

    def _read_command(
        self, command: bytes, capacity: int, cancel: CancellationToken
    ) -> bytes:
        if capacity > self._max_transfer_bytes:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Command exceeds the adapter transfer limit",
            )
        data = ctypes.create_string_buffer(capacity + mmap.PAGESIZE - 1)
        address = (ctypes.addressof(data) + mmap.PAGESIZE - 1) & -mmap.PAGESIZE
        cdb = ctypes.create_string_buffer(command)
        sense = ctypes.create_string_buffer(64)
        request = SgRequest()
        request.interface_id = ord("S")
        request.direction = -3 if capacity else -1
        request.command_length = len(command)
        request.sense_capacity = 64
        request.data_length = capacity
        request.data = address if capacity else None
        request.command = ctypes.addressof(cdb)
        request.sense = ctypes.addressof(sense)
        request.timeout = 15_000
        payload = bytearray(bytes(request))
        self._invoke(SG_IO, payload, cancel)
        result = SgRequest.from_buffer_copy(payload)

        if result.sense_length > 64 or not 0 <= result.residual <= capacity:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid SCSI transfer lengths"
            )
        if result.host_status:
            code = (
                DeviceErrorCode.TIMEOUT
                if result.host_status == 3
                else DeviceErrorCode.READ_FAILED
            )
            raise DeviceError(code, f"SCSI host status {result.host_status}")
        if result.status or result.driver_status or result.info & 1:
            raise _scsi_error(sense.raw[: result.sense_length])

        return ctypes.string_at(address, capacity - result.residual)

    def position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        return position_samples(self._read_command, start, end, cancel, play=play)

    def toc(self, cancel: CancellationToken) -> bytes:
        command = bytearray(10)
        command[0], command[1], command[2] = 0x43, 2, 2
        command[7:9] = (4).to_bytes(2, "big")
        header = self._read_command(bytes(command), 4, cancel)
        if len(header) != 4:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Missing full TOC header"
            )
        size = int.from_bytes(header[:2], "big") + 2
        if not 4 <= size <= MAX_TOC_BYTES:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid full TOC length"
            )

        command[7:9] = size.to_bytes(2, "big")
        return self._read_command(bytes(command), size, cancel)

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
        chunks = []
        consumed = 0
        stride = SECTOR_BYTES + (294 if c2 else 0)
        limit = min(64, self._max_transfer_bytes // stride)
        if limit < 1:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "Transfer limit cannot fit a C2 sector"
            )
        while consumed < count:
            amount = min(limit, count - consumed)
            command = bytearray(12)
            command[0], command[1], command[9] = 0xBE, 4, 0x12 if c2 else 0x10
            command[2:6] = (start + consumed).to_bytes(4, "big")
            command[6:9] = amount.to_bytes(3, "big")
            capacity = amount * stride
            data = self._read_command(bytes(command), capacity, cancel)
            if len(data) != capacity:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Linux returned an incomplete audio transfer",
                )
            chunks.append(data)
            consumed += amount
        return b"".join(chunks)

    def subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        """Read addressed, interleaved raw P-W bytes without main-channel data."""
        if (
            not 0 <= start <= 0xFFFFFFFF
            or not 1 <= count <= 64
            or start + count > 0x100000000
        ):
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Invalid native CD subchannel range"
            )

        chunks = []
        consumed = 0
        limit = min(64, self._max_transfer_bytes // SUBCHANNEL_BYTES)
        while consumed < count:
            amount = min(limit, count - consumed)
            command = bytearray(12)
            # READ CD: any sector type, no main-channel areas, raw P-W selector.
            command[0], command[10] = 0xBE, 1
            command[2:6] = (start + consumed).to_bytes(4, "big")
            command[6:9] = amount.to_bytes(3, "big")
            capacity = amount * SUBCHANNEL_BYTES
            data = self._read_command(bytes(command), capacity, cancel)
            if len(data) != capacity:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Linux returned an incomplete subchannel transfer",
                )
            chunks.append(data)
            consumed += amount
        return b"".join(chunks)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._closer(self._fd)
