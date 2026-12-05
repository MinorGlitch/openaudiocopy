"""Why a disc has no CD table of contents: a DVD, a blank or unfinished CD-R.

Drives refuse READ TOC's full TOC with Illegal Request when the disc has none.
GET CONFIGURATION names the disc's current profile and READ DISC INFORMATION
says whether it is blank or has an unfinished session, so the window can say
what is in the drive instead of reporting a failed check.
"""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

Command = Callable[[bytes, int, CancellationToken], bytes]

CONFIGURATION_HEADER = 8
DISC_INFORMATION = 34
# Disc status in READ DISC INFORMATION, byte 2, bits 0-1.
BLANK, INCOMPLETE = 0, 1


def _profile(command: Command, cancel: CancellationToken) -> int | None:
    cdb = bytearray(10)
    cdb[0], cdb[1] = 0x46, 1
    cdb[7:9] = CONFIGURATION_HEADER.to_bytes(2, "big")
    data = command(bytes(cdb), CONFIGURATION_HEADER, cancel)
    if len(data) < CONFIGURATION_HEADER:
        return None
    return int.from_bytes(data[6:8], "big")


def _disc_status(command: Command, cancel: CancellationToken) -> int | None:
    cdb = bytearray(10)
    cdb[0] = 0x51
    cdb[7:9] = DISC_INFORMATION.to_bytes(2, "big")
    data = command(bytes(cdb), DISC_INFORMATION, cancel)
    if len(data) < 3:
        return None
    return data[2] & 0x03


def not_audio_reason(command: Command, cancel: CancellationToken) -> str | None:
    """What the drive holds, when that explains a refused TOC; else None."""
    try:
        profile = _profile(command, cancel)
    except DeviceError:
        profile = None
    if profile is not None and 0x10 <= profile <= 0x3F:
        return "The drive holds a DVD, not an audio CD."
    if profile is not None and 0x40 <= profile <= 0x5F:
        return "The drive holds a Blu-ray or HD DVD disc, not an audio CD."

    try:
        status = _disc_status(command, cancel)
    except DeviceError:
        return None
    if status == BLANK:
        return "The CD in the drive is blank."
    if status == INCOMPLETE:
        return "The CD in the drive has no finished session, so it has no audio yet."
    return None


def read_toc_or_explain(
    read: Callable[[], bytes], command: Command, cancel: CancellationToken
) -> bytes:
    """Read the full TOC; a refusal on a disc without one says what the disc is."""
    try:
        return read()
    except DeviceError as error:
        if error.code != DeviceErrorCode.UNSUPPORTED:
            raise
        reason = not_audio_reason(command, cancel)
        if reason is None:
            raise
        raise DeviceError(DeviceErrorCode.NOT_AUDIO, reason) from error
