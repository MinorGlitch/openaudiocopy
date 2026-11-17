"""MMC nominal read rates; capabilities page 2A is not a speed enumeration."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.drive_speed import DriveSpeed, validate_rate

MAX_MODE_BYTES = 4096
type Command = Callable[[bytes, int, CancellationToken], bytes]


def _rate(raw: bytes) -> int | None:
    value = int.from_bytes(raw, "big")
    return value if 0 < value < 65535 else None


def decode_speed(data: bytes) -> DriveSpeed:
    def invalid() -> DeviceError:
        return DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Invalid drive capabilities response"
        )

    if len(data) < 8 or len(data) > MAX_MODE_BYTES:
        raise invalid()
    if int.from_bytes(data[:2], "big") + 2 != len(data):
        raise invalid()
    offset = 8 + int.from_bytes(data[6:8], "big")
    if offset > len(data):
        raise invalid()
    found = None
    while offset < len(data):
        if offset + 2 > len(data):
            raise invalid()
        subpage = bool(data[offset] & 0x40)
        header = 4 if subpage else 2
        if offset + header > len(data):
            raise invalid()
        size = header + (
            int.from_bytes(data[offset + 2 : offset + 4], "big")
            if subpage
            else data[offset + 1]
        )
        if offset + size > len(data):
            raise invalid()
        if data[offset] & 0x3F == 0x2A:
            if subpage or size < 16 or found is not None:
                raise invalid()
            page = data[offset : offset + size]
            found = DriveSpeed(
                current_kbps=_rate(page[14:16]), maximum_kbps=_rate(page[8:10])
            )
        offset += size
    if found is None:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED, "Read-speed capabilities are unavailable"
        )
    return found


def read_speed(
    command: Command, cancel: CancellationToken, *, maximum_bytes: int = MAX_MODE_BYTES
) -> DriveSpeed:
    cdb = bytearray(10)
    cdb[0], cdb[1], cdb[2] = 0x5A, 8, 0x2A
    cdb[7:9] = (8).to_bytes(2, "big")
    header = command(bytes(cdb), 8, cancel)
    if len(header) != 8:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Incomplete capabilities header"
        )
    size = int.from_bytes(header[:2], "big") + 2
    if not 8 <= size <= MAX_MODE_BYTES:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Invalid capabilities length"
        )
    if size > maximum_bytes:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED,
            "Capabilities exceed the adapter transfer limit",
        )
    cdb[7:9] = size.to_bytes(2, "big")
    data = command(bytes(cdb), size, cancel)
    cancel.check()
    if len(data) != size:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Incomplete capabilities response"
        )
    return decode_speed(data)


def set_speed(command: Command, kbps: int | None, cancel: CancellationToken) -> None:
    if kbps is not None:
        validate_rate(kbps)
    cdb = bytearray(12)
    cdb[0] = 0xBB
    rate = 0xFFFF if kbps is None else kbps
    cdb[2:4] = rate.to_bytes(2, "big")
    cdb[4:6] = b"\xff\xff"
    if command(bytes(cdb), 0, cancel):
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Unexpected SET CD SPEED payload"
        )
    cancel.check()
