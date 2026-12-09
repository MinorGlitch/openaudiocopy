"""Bounded MMC metadata transfers, independent of each operating system's ABI."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.disc_metadata.identifiers import valid_catalog, valid_isrc

MAX_CD_TEXT_BYTES = 65535
IDENTIFIER_BYTES = 24
TocReader = Callable[[int, CancellationToken], bytes]
Command = Callable[[bytes, int, CancellationToken], bytes]
# A CD-Text reply that holds no packs: its length covers the reserved bytes.
EMPTY_CD_TEXT = b"\x00\x02\x00\x00"
# GET CONFIGURATION's CD Read feature; its CD-Text bit says the drive reads
# CD-Text with READ TOC/PMA/ATIP format 5.
CD_READ_FEATURE = 0x1E


def cd_text_size(header: bytes) -> int:
    if not isinstance(header, bytes) or len(header) != 4:
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Missing CD-Text header")
    size = int.from_bytes(header[:2], "big") + 2
    if not 4 <= size <= MAX_CD_TEXT_BYTES or (size - 4) % 18:
        raise DeviceError(DeviceErrorCode.INVALID_RESPONSE, "Invalid CD-Text length")
    return size


def read_cd_text(
    reader: TocReader, cancel: CancellationToken, *, command: Command | None
) -> bytes:
    """The disc's CD-Text, or an empty reply when the disc has none.

    Drives reject the CD-Text request on a disc without CD-Text, as they do
    when they cannot read CD-Text at all. With `command`, a rejected request
    from a drive that declares CD-Text reading counts as a disc without it.
    Every reader that can send MMC commands passes one; None is for readers
    that cannot ask the drive.
    """
    cancel.check()
    try:
        header = reader(4, cancel)
    except DeviceError as error:
        if error.code != DeviceErrorCode.UNSUPPORTED or command is None:
            raise
        if not reads_cd_text(command, cancel):
            raise
        return EMPTY_CD_TEXT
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


def reads_cd_text(command: Command, cancel: CancellationToken) -> bool:
    """Whether the drive declares that it reads CD-Text."""
    cdb = bytearray(10)
    cdb[0], cdb[1] = 0x46, 2
    cdb[2:4] = CD_READ_FEATURE.to_bytes(2, "big")
    cdb[7:9] = (16).to_bytes(2, "big")
    try:
        reply = command(bytes(cdb), 16, cancel)
    except DeviceError:
        return False

    feature = reply[8:]
    return (
        len(feature) >= 5
        and int.from_bytes(feature[0:2], "big") == CD_READ_FEATURE
        and bool(feature[4] & 1)
    )
