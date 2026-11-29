"""SCSI sense decoding shared by the optical transports."""

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode


class UnrecoveredReadError(DeviceError):
    """The device reported a medium read error on the current command."""


class DeferredReadError(DeviceError):
    """The device reported an unrecovered medium read on an earlier command."""


def sense_fields(sense: bytes) -> tuple[int, int, int] | None:
    response = sense[0] & 0x7F if sense else 0
    if response in (0x70, 0x71) and len(sense) >= 14:
        return sense[2] & 0x0F, sense[12], sense[13]
    if response in (0x72, 0x73) and len(sense) >= 4:
        return sense[1] & 0x0F, sense[2], sense[3]
    return None


def sense_failure(
    sense: bytes,
    fields: tuple[int, int, int] | None,
    code: DeviceErrorCode,
    message: str,
) -> DeviceError:
    if (
        fields is not None
        and fields[:2] == (3, 0x11)
        and code == DeviceErrorCode.READ_FAILED
    ):
        # Deferred sense may refer to another address. A padded or short sense
        # response must not identify the current eviction window as damaged.
        response = sense[0] & 0x7F
        if (response in (0x70, 0x71) and sense[7] >= 6) or (
            response in (0x72, 0x73) and len(sense) >= 8
        ):
            if response in (0x71, 0x73):
                return DeferredReadError(code, message)
            return UnrecoveredReadError(code, message)
    return DeviceError(code, message)


def command_error(sense: bytes) -> DeviceError:
    fields = sense_fields(sense)
    if fields is None:
        return DeviceError(
            DeviceErrorCode.READ_FAILED, "SCSI command failed without usable sense data"
        )
    key, asc, ascq = fields
    if asc == 0x3A:
        code = DeviceErrorCode.NO_MEDIA
    elif key == 6:
        code = DeviceErrorCode.MEDIA_CHANGED
    elif key == 5:
        code = DeviceErrorCode.UNSUPPORTED
    elif (asc, ascq) == (0x3E, 0x02):
        code = DeviceErrorCode.TIMEOUT
    else:
        code = DeviceErrorCode.READ_FAILED
    return sense_failure(
        sense, fields, code, f"SCSI sense {key:02x}/{asc:02x}/{ascq:02x}"
    )
