"""Bounded buffered SCSI commands through the Windows CD-ROM class device.

The 64-bit SCSI_PASS_THROUGH ABI uses fixed-width ULONG fields and one ULONG_PTR.
The class driver supplies path/target/LUN. No adapter device is opened directly.
"""

import ctypes

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from ..scsi_sense import command_error
from .kernel import KernelCalls

SCSI_PASS_THROUGH = 0x4D004
SENSE_BYTES = 64
COMMAND_TIMEOUT_SECONDS = 15
# SCSI_PASS_THROUGH data directions.
DATA_OUT = 0
DATA_IN = 1
DATA_UNSPECIFIED = 2


class ScsiPassThrough(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint16),
        ("status", ctypes.c_uint8),
        ("path_id", ctypes.c_uint8),
        ("target_id", ctypes.c_uint8),
        ("lun", ctypes.c_uint8),
        ("command_length", ctypes.c_uint8),
        ("sense_length", ctypes.c_uint8),
        ("direction", ctypes.c_uint8),
        ("data_length", ctypes.c_uint32),
        ("timeout", ctypes.c_uint32),
        ("data_offset", ctypes.c_uint64),
        ("sense_offset", ctypes.c_uint32),
        ("command", ctypes.c_uint8 * 16),
    ]


class ScsiTransport:
    def __init__(
        self, api: KernelCalls, handle: int, alignment: int, maximum_bytes: int = 16
    ) -> None:
        if not 0 < alignment <= 1024 * 1024 or alignment & (alignment - 1):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid SCSI buffer alignment"
            )
        if not 0 < maximum_bytes <= 16 * 1024:
            raise ValueError("Invalid SCSI transfer limit")
        self.maximum_bytes = maximum_bytes
        self.api = api
        self.handle = handle
        self.alignment = alignment

    def command(
        self, command: bytes, capacity: int, cancel: CancellationToken
    ) -> bytes:
        """Send a command that returns at most capacity bytes, or none."""
        direction = DATA_IN if capacity else DATA_UNSPECIFIED
        return self._pass_through(command, direction, capacity, b"", cancel)

    def send(self, command: bytes, data: bytes, cancel: CancellationToken) -> None:
        """Send a command with data out, such as MODE SELECT's parameter list."""
        if not data:
            raise ValueError("A data-out SCSI command needs data")
        self._pass_through(command, DATA_OUT, len(data), data, cancel)

    def _pass_through(
        self,
        command: bytes,
        direction: int,
        length: int,
        data: bytes,
        cancel: CancellationToken,
    ) -> bytes:
        cancel.check()
        if not 1 <= len(command) <= 16 or not 0 <= length <= self.maximum_bytes:
            raise ValueError("SCSI command exceeds the configured transfer limit")

        # The buffered request carries the header, the sense area and then the
        # data, aligned for the adapter. Data out travels in the same buffer.
        header_size = ctypes.sizeof(ScsiPassThrough)
        data_offset = (header_size + SENSE_BYTES + self.alignment - 1) & -self.alignment
        size = data_offset + length if length else header_size + SENSE_BYTES
        request = ScsiPassThrough()
        request.length = header_size
        request.command_length = len(command)
        request.sense_length = SENSE_BYTES
        request.direction = direction
        request.data_length = length
        request.timeout = COMMAND_TIMEOUT_SECONDS
        request.data_offset = data_offset if length else 0
        request.sense_offset = header_size
        request.command[: len(command)] = command
        payload = bytearray(bytes(request) + bytes(size - header_size))
        payload[data_offset : data_offset + len(data)] = data

        response = self.api.control(
            self.handle,
            SCSI_PASS_THROUGH,
            bytes(payload),
            size,
            alignment=self.alignment,
        )
        cancel.check()
        if not header_size <= len(response) <= size:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Incomplete SCSI response header"
            )
        result = ScsiPassThrough.from_buffer_copy(response)
        if (
            result.length != header_size
            or result.command_length != request.command_length
            or bytes(result.command) != bytes(request.command)
            or result.direction != request.direction
            or result.data_offset != request.data_offset
            or result.sense_offset != request.sense_offset
            or result.data_length > length
            or result.sense_length > SENSE_BYTES
            or result.sense_offset + result.sense_length > len(response)
        ):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Invalid SCSI response lengths or offsets",
            )
        if result.status:
            sense = response[
                result.sense_offset : result.sense_offset + result.sense_length
            ]
            raise command_error(sense)

        if direction != DATA_IN:
            return b""
        if result.data_length and result.data_offset + result.data_length > len(
            response
        ):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Incomplete SCSI data transfer"
            )
        return response[result.data_offset : result.data_offset + result.data_length]
