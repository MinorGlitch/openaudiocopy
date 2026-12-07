"""Ownership and MMC commands through a macOS SCSI device."""

from collections.abc import Callable
from typing import Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.drive_speed import DriveSpeed
from openaudiocopy.core.models.read_command import DEFAULT_METHOD, ReadMethod
from openaudiocopy.core.models.units import SECTOR_BYTES, SectorAddress, SectorCount
from openaudiocopy.devices.hardware.mmc_media import read_toc_or_explain

from ..mmc_audio import (
    ANY_SECTOR,
    EdgeAddressing,
    EdgeForms,
    read_cd_audio,
    read_cd_command,
    sector_chunks,
    validate_sector_range,
)
from ..mmc_metadata import (
    IDENTIFIER_BYTES,
    decode_identifier,
    identifier_command,
    read_cd_text,
)
from ..mmc_speed import read_speed, set_speed
from ..read_commands import AUDIO_READ_OPCODES
from ..scsi_sense import sense_failure, sense_fields
from ..toc import MAX_TOC_BYTES, decode_toc

COMMAND_TIMEOUT_MS = 10_000
AUDIO_READ_TIMEOUT_MS = 30_000
MAX_AUDIO_BYTES = 64 * (SECTOR_BYTES + 294)
SUBCHANNEL_BYTES = 96
type CommandReply = tuple[int, int, int, int, bytes, bytes]


class DirectOwner(Protocol):
    def acquire(
        self,
        expected_media_id: int,
        bsd_name: str,
        cancelled: Callable[[], bool],
    ) -> None: ...

    def command(self, cdb: bytes, capacity: int, timeout_ms: int) -> CommandReply: ...

    @property
    def media_unchanged(self) -> bool: ...

    @property
    def cleanup_error(self) -> str | None: ...

    def close(self) -> int | None: ...


def check_read_method(method: ReadMethod) -> None:
    """Refuse a method the native command channel cannot send.

    Density changes the block mode with MODE SELECT, which carries data to the
    drive. The native channel transfers data only from the drive.
    """
    if method.density:
        raise DeviceError(
            DeviceErrorCode.UNSUPPORTED,
            f"Read command {method.label} needs a mode change this macOS drive "
            "path cannot send",
        )


def optical_error(error: BaseException) -> DeviceError:
    """Translate OpticalError without importing the platform extension."""
    raw = getattr(error, "code", None)
    code = raw & 0xFFFFFFFF if isinstance(raw, int) else None
    return DeviceError(_io_error_code(code), str(error))


def _io_error_code(code: int | None) -> DeviceErrorCode:
    if code is None:
        return DeviceErrorCode.READ_FAILED
    return {
        0xE00002C0: DeviceErrorCode.DISCONNECTED,
        0xE00002C1: DeviceErrorCode.PERMISSION_DENIED,
        0xE00002C2: DeviceErrorCode.INVALID_RESPONSE,
        0xE00002C5: DeviceErrorCode.BUSY,
        0xE00002C7: DeviceErrorCode.UNSUPPORTED,
        0xE00002CD: DeviceErrorCode.CLOSED,
        0xE00002D5: DeviceErrorCode.BUSY,
        0xE00002D6: DeviceErrorCode.TIMEOUT,
        0xE00002D7: DeviceErrorCode.DISCONNECTED,
        0xE00002D9: DeviceErrorCode.DISCONNECTED,
        0xE00002E2: DeviceErrorCode.PERMISSION_DENIED,
        0xE00002E4: DeviceErrorCode.MEDIA_CHANGED,
        0xE00002E6: DeviceErrorCode.UNSUPPORTED,
        0xE00002E8: DeviceErrorCode.INVALID_RESPONSE,
    }.get(code, DeviceErrorCode.READ_FAILED)


def _sense_error(fields: tuple[int, int, int] | None) -> DeviceErrorCode:
    if fields is None:
        return DeviceErrorCode.READ_FAILED

    key, asc, ascq = fields
    if key == 6 or (key == 2 and asc == 0x3A):
        return DeviceErrorCode.MEDIA_CHANGED
    if key == 5:
        return DeviceErrorCode.UNSUPPORTED
    if (asc, ascq) == (0x3E, 0x02):
        return DeviceErrorCode.TIMEOUT
    return DeviceErrorCode.READ_FAILED


def _completion_error(reply: CommandReply) -> DeviceError | None:
    io_return, service, status, _, sense, _ = reply
    if io_return:
        code = _io_error_code(io_return & 0xFFFFFFFF)
        if code == DeviceErrorCode.DISCONNECTED:
            code = DeviceErrorCode.MEDIA_CHANGED
        return DeviceError(
            code, f"Optical command failed: IOReturn 0x{io_return & 0xFFFFFFFF:08X}"
        )

    if service == 2 and status == 0:
        return None

    # SCSITask.h assigns different status values to delivery failures and
    # completed target commands. In particular, delivery status 2 is a timeout.
    detail = f"Optical command failed: service {service}, status 0x{status:02X}"
    if service == 1:
        if status in (1, 2):
            code = DeviceErrorCode.TIMEOUT
        elif status in (4, 5):
            code = DeviceErrorCode.MEDIA_CHANGED
        else:
            code = DeviceErrorCode.READ_FAILED
    elif service == 2 and status == 2:
        fields = sense_fields(sense)
        code = _sense_error(fields)
        if fields is not None:
            key, asc, ascq = fields
            detail += f", sense key 0x{key:02X}, ASC 0x{asc:02X}, ASCQ 0x{ascq:02X}"
        else:
            raw = sense[:32].hex(" ").upper() or "none"
            if len(sense) > 32:
                raw += " ..."
            detail += f", unrecognized sense: {raw}"
        return sense_failure(sense, fields, code, detail)
    elif service == 2 and status in (8, 0x18, 0x28):
        code = DeviceErrorCode.BUSY
    elif service == 0:
        code = DeviceErrorCode.INVALID_RESPONSE
    else:
        code = DeviceErrorCode.READ_FAILED

    return DeviceError(code, detail)


class DirectCd:
    def __init__(self, owner: DirectOwner) -> None:
        self._owner = owner
        self._closed = False
        self._media_valid = True
        self._closed_media: int | None = None
        self._read_method = DEFAULT_METHOD
        self._edges = EdgeAddressing()

    @property
    def read_method(self) -> ReadMethod:
        return self._read_method

    def edge_forms(self) -> EdgeForms:
        """The READ CD form the drive last answered at each edge."""
        return self._edges.answered

    def use_read_method(self, method: ReadMethod, cancel: CancellationToken) -> None:
        """Read audio with this method from now on."""
        cancel.check()
        check_read_method(method)
        if method == self._read_method:
            return
        self._read_method = method
        self._edges = EdgeAddressing()

    @property
    def owner(self) -> DirectOwner:
        return self._owner

    @property
    def media_unchanged(self) -> bool:
        return self._media_valid and self._owner.media_unchanged

    @property
    def cleanup_error(self) -> str | None:
        return self._owner.cleanup_error

    def acquire(
        self,
        expected_media_id: int,
        bsd_name: str,
        cancel: CancellationToken,
    ) -> None:
        cancel.check()
        if self._closed:
            raise DeviceError(DeviceErrorCode.CLOSED, "The optical session is closed")

        try:
            self._owner.acquire(expected_media_id, bsd_name, lambda: cancel.cancelled)
        except RuntimeError as error:
            if not isinstance(getattr(error, "code", None), int):
                raise
            mapped = optical_error(error)
            if mapped.code == DeviceErrorCode.DISCONNECTED:
                mapped = DeviceError(DeviceErrorCode.MEDIA_CHANGED, str(mapped))
            if mapped.code == DeviceErrorCode.MEDIA_CHANGED:
                self._media_valid = False
            # Native acquisition settles pending unmount work and cleans up
            # before raising. Cancellation alone does not mean the disc changed.
            cancel.check()
            raise mapped from error

        cancel.check()
        if not self.media_unchanged:
            self._media_valid = False
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "The disc has changed")

    def _command(self, cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        if self._closed:
            raise DeviceError(DeviceErrorCode.CLOSED, "The optical session is closed")
        if not self.media_unchanged:
            raise DeviceError(DeviceErrorCode.MEDIA_CHANGED, "The disc has changed")

        # The native call returns only after the command has settled. Its timeout
        # is a transport request, not a guaranteed wall-clock cancellation bound.
        timeout_ms = COMMAND_TIMEOUT_MS
        if cdb[0] in AUDIO_READ_OPCODES:
            timeout_ms = AUDIO_READ_TIMEOUT_MS
        try:
            reply = self._owner.command(cdb, capacity, timeout_ms)
        except RuntimeError as error:
            if not isinstance(getattr(error, "code", None), int):
                raise
            mapped = optical_error(error)
            if mapped.code == DeviceErrorCode.DISCONNECTED:
                mapped = DeviceError(DeviceErrorCode.MEDIA_CHANGED, str(mapped))
            if mapped.code == DeviceErrorCode.MEDIA_CHANGED:
                self._media_valid = False
            cancel.check()
            raise mapped from error

        error = _completion_error(reply)
        if error is not None and error.code == DeviceErrorCode.MEDIA_CHANGED:
            self._media_valid = False
        if not self.media_unchanged:
            self._media_valid = False
            detail = str(error) if error is not None else "The disc has changed"
            error = DeviceError(DeviceErrorCode.MEDIA_CHANGED, detail)
        cancel.check()
        if error is not None:
            raise error

        _, _, _, transferred, _, data = reply
        if not 0 <= transferred <= capacity or transferred != len(data):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE,
                "Optical command returned an invalid transfer length",
            )
        return data

    def toc(self, cancel: CancellationToken) -> bytes:
        return read_toc_or_explain(
            lambda: self._full_toc(cancel), self._command, cancel
        )

    def _full_toc(self, cancel: CancellationToken) -> bytes:
        cdb = bytearray(10)
        cdb[0], cdb[1], cdb[2] = 0x43, 2, 2
        cdb[7:9] = MAX_TOC_BYTES.to_bytes(2, "big")
        data = self._command(bytes(cdb), MAX_TOC_BYTES, cancel)
        if len(data) < 4:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Missing full TOC header"
            )
        size = int.from_bytes(data[:2], "big") + 2
        if not 4 <= size <= len(data):
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid full TOC length"
            )

        data = data[:size]
        decode_toc(data, media_id="macos-direct")
        return data

    def audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        c2: bool = False,
    ) -> bytes:
        validate_sector_range(start, count)
        if start < 0:
            raise DeviceError(
                DeviceErrorCode.OUT_OF_RANGE, "Audio read precedes the program area"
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
        return read_cd_audio(
            self._command,
            start,
            count,
            MAX_AUDIO_BYTES,
            cancel,
            c2=c2,
            method=self._read_method,
            edges=edges,
        )

    def subchannel(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
    ) -> bytes:
        # Match the ioctl path: some drives reject subchannel-only requests.
        # All main-channel areas occupy 2352 bytes for every CD sector type.
        stride = SECTOR_BYTES + SUBCHANNEL_BYTES
        chunks = []
        for position, amount in sector_chunks(start, count, 64):
            cdb = read_cd_command(
                position,
                amount,
                sector_type=ANY_SECTOR,
                main_channel=0xF8,
                subchannel=1,
            )
            data = self._command(cdb, amount * stride, cancel)
            if len(data) != amount * stride:
                raise DeviceError(
                    DeviceErrorCode.INVALID_RESPONSE,
                    "Incomplete READ CD subchannel transfer",
                )
            chunks.extend(
                data[offset + SECTOR_BYTES : offset + stride]
                for offset in range(0, len(data), stride)
            )
        return b"".join(chunks)

    def read_speed(self, cancel: CancellationToken) -> DriveSpeed:
        return read_speed(self._command, cancel)

    def set_read_speed(self, kbps: int | None, cancel: CancellationToken) -> None:
        set_speed(self._command, kbps, cancel)

    def cd_text(self, cancel: CancellationToken) -> bytes:
        def read(size: int, token: CancellationToken) -> bytes:
            cdb = bytearray(10)
            cdb[0], cdb[2] = 0x43, 5
            cdb[7:9] = size.to_bytes(2, "big")
            return self._command(bytes(cdb), size, token)

        return read_cd_text(read, cancel, command=self._command)

    def catalog(self, cancel: CancellationToken) -> str | None:
        data = self._command(identifier_command(), IDENTIFIER_BYTES, cancel)
        return decode_identifier(data)

    def isrc(self, track_number: int, cancel: CancellationToken) -> str | None:
        data = self._command(identifier_command(track_number), IDENTIFIER_BYTES, cancel)
        return decode_identifier(data, track=track_number)

    def close(self) -> int | None:
        if not self._closed:
            media_id = self._owner.close()
            if self._media_valid:
                self._closed_media = media_id
            self._closed = True
        return self._closed_media
