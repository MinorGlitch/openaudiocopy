"""Bounded buffered SCSI commands through the Windows CD-ROM class device.

The 64-bit SCSI_PASS_THROUGH ABI uses fixed-width ULONG fields and one ULONG_PTR.
The class driver supplies path/target/LUN. No adapter device is opened directly.
"""

import ctypes

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from .kernel import KernelCalls

SCSI_PASS_THROUGH = 0x4D004
SENSE_BYTES = 64
COMMAND_TIMEOUT_SECONDS = 15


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


def _command_error(sense: bytes) -> DeviceError:
    response = sense[0] & 0x7F if sense else 0
    if response in (0x70, 0x71) and len(sense) >= 14:
        key, asc, ascq = sense[2] & 15, sense[12], sense[13]
    elif response in (0x72, 0x73) and len(sense) >= 4:
        key, asc, ascq = sense[1] & 15, sense[2], sense[3]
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
        cancel.check()
        if not 1 <= len(command) <= 16 or not 0 <= capacity <= self.maximum_bytes:
            raise ValueError("SCSI command exceeds the configured transfer limit")

        header_size = ctypes.sizeof(ScsiPassThrough)
        data_offset = (header_size + SENSE_BYTES + self.alignment - 1) & -self.alignment
        size = data_offset + capacity if capacity else header_size + SENSE_BYTES
        request = ScsiPassThrough()
        request.length = header_size
        request.command_length = len(command)
        request.sense_length = SENSE_BYTES
        request.direction = 1 if capacity else 2
        request.data_length = capacity
        request.timeout = COMMAND_TIMEOUT_SECONDS
        request.data_offset = data_offset if capacity else 0
        request.sense_offset = header_size
        request.command[: len(command)] = command
        payload = bytes(request) + bytes(size - header_size)

        response = self.api.control(
            self.handle,
            SCSI_PASS_THROUGH,
            payload,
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
            or result.data_length > capacity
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
            raise _command_error(sense)
        if result.data_length and result.data_offset + result.data_length > len(
            response
        ):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Incomplete SCSI data transfer"
            )
        return response[result.data_offset : result.data_offset + result.data_length]
