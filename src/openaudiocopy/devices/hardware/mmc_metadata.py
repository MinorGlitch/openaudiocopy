"""Bounded MMC metadata transfers, independent of each operating system's ABI."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.disc_metadata.identifiers import valid_catalog, valid_isrc

MAX_CD_TEXT_BYTES = 65535
IDENTIFIER_BYTES = 24
TocReader = Callable[[int, CancellationToken], bytes]


def cd_text_size(header: bytes) -> int:
    if not isinstance(header, bytes) or len(header) != 4:
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Missing CD-Text header")
    size = int.from_bytes(header[:2], "big") + 2
    if not 4 <= size <= MAX_CD_TEXT_BYTES or (size - 4) % 18:
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Invalid CD-Text length")
    return size


def read_cd_text(reader: TocReader, cancel: CancellationToken) -> bytes:
    cancel.check()
    header = reader(4, cancel)
    cancel.check()
    size = cd_text_size(header)
    if size == 4:
        return header
    data = reader(size, cancel)
    cancel.check()
    if not isinstance(data, bytes) or len(data) != size or data[:4] != header:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Incomplete or changed CD-Text transfer"
        )
    return data


def validate_catalog(value: str | None) -> str | None:
    if value is not None and not valid_catalog(value):
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Invalid media catalog number"
        )
    return value


def validate_isrc(value: str | None) -> str | None:
    if value is None:
        return None
    if not valid_isrc(value):
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Invalid track ISRC")
    return value.upper()


def validate_track(track: int) -> None:
    if type(track) is not int or not 1 <= track <= 99:
        raise DeviceError(DeviceErrorCode.OUT_OF_RANGE, "Invalid ISRC track number")


def decode_identifier(data: bytes, *, track: int | None = None) -> str | None:
    if track is not None:
        validate_track(track)
    format_code = 2 if track is None else 3
    if (
        not isinstance(data, bytes)
        or len(data) != IDENTIFIER_BYTES
        or int.from_bytes(data[2:4], "big") != IDENTIFIER_BYTES - 4
        or data[4] != format_code
        or (track is not None and data[6] != track)
    ):
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Invalid identifier subchannel response"
        )
    # Audio status belongs to an earlier playback command, not this metadata read.
    if not data[8] & 0x80:
        return None
    length = 13 if track is None else 12
    try:
        value = data[9 : 9 + length].decode("ascii")
    except UnicodeError as error:
        raise DeviceError(
            DeviceErrorCode.INVALID_RESPONSE, "Non-ASCII disc identifier"
        ) from error
    return validate_catalog(value) if track is None else validate_isrc(value)


def identifier_command(track: int | None = None) -> bytes:
    command = bytearray(10)
    command[0], command[2], command[3] = 0x42, 0x40, 2
    if track is not None:
        validate_track(track)
        command[3], command[6] = 3, track
    command[7:9] = IDENTIFIER_BYTES.to_bytes(2, "big")
    return bytes(command)
