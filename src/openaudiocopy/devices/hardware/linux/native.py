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
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.core.models.read_command import DEFAULT_METHOD, ReadMethod
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount
from openaudiocopy.devices.hardware.mmc_media import read_toc_or_explain

from ..mmc_audio import EdgeAddressing, EdgeForms, read_cd_audio, read_cd_subchannel
from ..mmc_metadata import (
    IDENTIFIER_BYTES,
    decode_identifier,
    identifier_command,
    read_cd_text,
)
from ..mmc_position import position_samples
from ..mmc_speed import read_speed, set_speed
from ..read_commands import BlockMode, enter_audio_blocks, restore_blocks
from ..scsi_sense import command_error
from ..toc import MAX_TOC_BYTES
from .discovery import LinuxDevice
from .limits import transfer_limit
from .vendor_channel import VendorChannel, shared_channel

SG_IO = 0x2285
SG_DXFER_TO_DEV = -2
SELECT_SPEED = 0x5322
DRIVE_STATUS = 0x5326
TIMED_MEDIA_CHANGE = 0x5396
GET_DISK_SEQUENCE = 0x80081280
CURRENT_SLOT = 0x7FFFFFFF
EJECT = 0x5309
CLOSE_TRAY = 0x5319
LOCK_DOOR = 0x5329
SUBCHANNEL_BYTES = 96
# Vendor read opcodes, which the kernel refuses from ordinary users.
VENDOR_OPCODES = (0xD4, 0xD5, 0xD8)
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


class NativeCd:
    def __init__(
        self,
        fd: int,
        call: IoctlCall = _ioctl,
        closer: Callable[[int], None] = os.close,
        *,
        max_transfer_bytes: int,
        device: LinuxDevice | None = None,
        vendor: VendorChannel | None = None,
    ) -> None:
        if max_transfer_bytes < SECTOR_BYTES:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED,
                "Adapter transfer limit is smaller than one audio sector",
            )
        self._fd, self._call, self._closer = fd, call, closer
        self._max_transfer_bytes = max_transfer_bytes
        self._closed = False
        self._tray_locked = False
        self._device = device
        # A channel given here belongs to this handle; otherwise the drive's
        # shared one is used, which lives until the application ends.
        self._vendor = vendor
        self._read_method = DEFAULT_METHOD
        self._edges = EdgeAddressing()
        # A read-write handle for MODE SELECT, opened only for Density, and the
        # block mode to put back when Density is no longer in use.
        self._write_fd: int | None = None
        self._former_blocks: BlockMode | None = None

    @property
    def read_method(self) -> ReadMethod:
        return self._read_method

    def edge_forms(self) -> EdgeForms:
        """The READ CD form the drive last answered at each edge."""
        return self._edges.answered

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        """Read audio with this method from now on."""
        if method == self._read_method:
            return
        self._leave_audio_blocks(cancel)
        self._read_method = method
        self._edges = EdgeAddressing()

    def set_tray(self, opened: bool, cancel: CancellationToken) -> None:
        self._invoke(EJECT if opened else CLOSE_TRAY, 0, cancel)

    def set_tray_locked(self, locked: bool, cancel: CancellationToken) -> None:
        cancel.check()
        if locked == self._tray_locked:
            return
        if locked:
            self._tray_locked = True
        try:
            self._invoke(LOCK_DOOR, int(locked), cancel)
        except DeviceError as error:
            # Linux sets keeplocked before issuing the hardware command. A
            # failed lock still needs an unlock unless the ioctl is unsupported.
            if locked and error.code == DeviceErrorCode.UNSUPPORTED:
                self._tray_locked = False
            raise
        self._tray_locked = locked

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
                    return cls(
                        fd,
                        max_transfer_bytes=transfer_limit(device.sysfs_path),
                        device=device,
                    )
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

        return read_cd_text(read, cancel, command=self._read_command)

    def catalog(self, cancel: CancellationToken) -> str | None:
        data = self._read_command(identifier_command(), IDENTIFIER_BYTES, cancel)
        return decode_identifier(data)

    def isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        data = self._read_command(
            identifier_command(track_number), IDENTIFIER_BYTES, cancel
        )
        return decode_identifier(data, track=track_number)

    def generation(self, cancel: CancellationToken) -> str:
        status = self._invoke(DRIVE_STATUS, CURRENT_SLOT, cancel)
        if status == 3:
            raise DeviceError(DeviceErrorCode.BUSY, "Optical drive is becoming ready")
        if status in (1, 2):
            raise DeviceError(
                DeviceErrorCode.NO_MEDIA, "No ready CD media in the drive"
            )
        if status != 4:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "Cannot determine the drive's media state"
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
            raise command_error(sense.raw[: result.sense_length])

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

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        return read_speed(
            self._read_command, cancel, maximum_bytes=self._max_transfer_bytes
        )

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        try:
            set_speed(self._read_command, kbps, cancel)
        except DeviceError as error:
            if error.code != DeviceErrorCode.PERMISSION_DENIED:
                raise
            # The read-only SG_IO handle can reject SET CD SPEED. Linux also
            # exposes this operation directly in integral multiples of 177 kB/s.
            multiplier = 0 if kbps is None else max(1, (kbps + 88) // 177)
            self._invoke(SELECT_SPEED, multiplier, cancel)

    def toc(self, cancel: CancellationToken) -> bytes:
        return read_toc_or_explain(
            lambda: self._full_toc(cancel), self._read_command, cancel
        )

    def _full_toc(self, cancel: CancellationToken) -> bytes:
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
        return self._audio(start, count, cancel, c2=c2, edges=None)

    def edge_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool = False,
    ) -> bytes:
        return self._audio(start, count, cancel, c2=c2, edges=self._edges)

    def _audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool,
        edges: EdgeAddressing | None,
    ) -> bytes:
        if self._read_method.density and self._former_blocks is None:
            self._former_blocks = enter_audio_blocks(
                self._read_command, self._write_command, self._read_method, cancel
            )
        return read_cd_audio(
            self._send,
            start,
            count,
            self._max_transfer_bytes,
            cancel,
            c2=c2,
            method=self._read_method,
            edges=edges,
        )

    def _send(self, command: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        """Send an audio read, vendor commands through the root helper."""
        if command[0] in VENDOR_OPCODES and VendorChannel.needed():
            return self._vendor_channel().command(command, capacity, cancel)
        return self._read_command(command, capacity, cancel)

    def _vendor_channel(self) -> VendorChannel:
        if self._vendor is None:
            if self._device is None:
                raise DeviceError(
                    DeviceErrorCode.PERMISSION_DENIED,
                    "Vendor read commands need administrator rights",
                )
            return shared_channel(self._device)
        return self._vendor

    def _write_command(
        self, command: bytes, data: bytes, cancel: CancellationToken
    ) -> None:
        """Send a command with data out, on a read-write handle.

        The kernel accepts MODE SELECT only on a handle opened for writing, so
        Density opens one when it first changes the block mode.
        """
        fd = self._writable()
        buffer = ctypes.create_string_buffer(data)
        cdb = ctypes.create_string_buffer(command)
        sense = ctypes.create_string_buffer(64)
        request = SgRequest()
        request.interface_id = ord("S")
        request.direction = SG_DXFER_TO_DEV
        request.command_length = len(command)
        request.sense_capacity = 64
        request.data_length = len(data)
        request.data = ctypes.addressof(buffer)
        request.command = ctypes.addressof(cdb)
        request.sense = ctypes.addressof(sense)
        request.timeout = 15_000
        payload = bytearray(bytes(request))
        cancel.check()
        try:
            self._call(fd, SG_IO, payload)
        except OSError as error:
            raise device_error(error) from error
        result = SgRequest.from_buffer_copy(payload)
        if result.host_status:
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, f"SCSI host status {result.host_status}"
            )
        if result.status or result.driver_status or result.info & 1:
            raise command_error(sense.raw[: min(64, result.sense_length)])

    def _writable(self) -> int:
        if self._write_fd is not None:
            return self._write_fd
        if self._device is None:
            raise DeviceError(
                DeviceErrorCode.UNSUPPORTED, "This drive handle cannot change modes"
            )
        try:
            self._write_fd = os.open(
                self._device.path,
                os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW,
            )
        except OSError as error:
            raise device_error(error) from error
        return self._write_fd

    def _leave_audio_blocks(self, cancel: CancellationToken) -> None:
        former, self._former_blocks = self._former_blocks, None
        if former is not None:
            restore_blocks(self._write_command, former, cancel)

    def subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        return read_cd_subchannel(
            self._read_command, start, count, self._max_transfer_bytes, cancel
        )

    def close(self) -> None:
        if self._closed:
            return
        try:
            try:
                self._leave_audio_blocks(CancellationToken())
            finally:
                self.set_tray_locked(False, CancellationToken())
        finally:
            self._closed = True
            self._closer(self._fd)
            if self._write_fd is not None:
                self._closer(self._write_fd)
                self._write_fd = None
            if self._vendor is not None:
                self._vendor.close()
