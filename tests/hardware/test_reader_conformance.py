"""Every reader that can send MMC commands answers the same drive the same way.

The drive's replies are the ones recorded on Windows; they come from the drive,
so each reader receives them through its own operating system's transport.
The IOKit reader cannot send MMC commands and is not part of this suite.
A failed audio read is compared between the Linux and Windows recordings.
"""

import copy
import ctypes
from collections.abc import Callable
from typing import Any

import pytest
from support.native_harness import LinuxMetadataHarness
from support.recordings import (
    LINUX_USB_DVD_RW,
    WINDOWS_USB_DVD_RW,
    RecordedLinuxIoctl,
    RecordedWindowsKernel,
    load_recording,
    recorded_exchange,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.linux.native import SG_IO, SgRequest
from openaudiocopy.devices.hardware.linux.native import NativeCd as LinuxCd
from openaudiocopy.devices.hardware.macos.direct import CommandReply, DirectCd
from openaudiocopy.devices.hardware.mmc_metadata import EMPTY_CD_TEXT
from openaudiocopy.devices.hardware.scsi_sense import UnrecoveredReadError
from openaudiocopy.devices.hardware.windows.discovery import WindowsDevice
from openaudiocopy.devices.hardware.windows.native import NativeCd as WindowsCd

RECORDING = load_recording(WINDOWS_USB_DVD_RW)
# The drive refused the CD-Text request for a disc without it: ILLEGAL
# REQUEST, invalid field in the command.
REFUSAL_SENSE = bytes.fromhex(
    recorded_exchange(RECORDING, "CD-Text through SCSI")["sense"]
)
# Its CD Read feature, which declares that it reads CD-Text.
CD_READ_FEATURE = bytes.fromhex(
    next(
        entry["data"]
        for entry in RECORDING["exchanges"]
        if entry["operation"] == "CD-Text" and entry["call"] == "scsi"
    )
)

type Reader = Callable[[bytes], Callable[[CancellationToken], bytes]]


def without_cd_text_reading(feature: bytes) -> bytes:
    """The same feature from a drive that does not read CD-Text."""
    changed = bytearray(feature)
    changed[12] &= 0xFE
    return bytes(changed)


def linux_reader(feature: bytes) -> Callable[[CancellationToken], bytes]:
    class RefusingDrive(LinuxMetadataHarness):
        def ioctl(self, fd: int, code: int, argument: int | bytearray) -> int:
            if code != SG_IO:
                return super().ioctl(fd, code, argument)
            assert isinstance(argument, bytearray)
            request = SgRequest.from_buffer(argument)
            command = ctypes.string_at(request.command, request.command_length)
            if command[:3] == b"\x43\0\x05":
                ctypes.memmove(request.sense, REFUSAL_SENSE, len(REFUSAL_SENSE))
                request.sense_length = len(REFUSAL_SENSE)
                request.status = 2
                return 0
            if command[0] == 0x46:
                ctypes.memmove(request.data, feature, len(feature))
                request.residual = request.data_length - len(feature)
                return 0
            return super().ioctl(fd, code, argument)

    drive = RefusingDrive()
    return drive.open(drive.devices[0]).cd_text


def macos_direct_reader(feature: bytes) -> Callable[[CancellationToken], bytes]:
    class RefusingOwner:
        media_unchanged = True
        cleanup_error = None

        def command(self, cdb: bytes, capacity: int, timeout_ms: int) -> CommandReply:
            if cdb[:3] == b"\x43\0\x05":
                return 0, 2, 2, 0, REFUSAL_SENSE, b""
            assert cdb[0] == 0x46
            return 0, 2, 0, len(feature), b"", feature

    return DirectCd(RefusingOwner()).cd_text  # pyrefly: ignore[bad-argument-type]


def windows_reader(feature: bytes) -> Callable[[CancellationToken], bytes]:
    recording: dict[str, Any] = copy.deepcopy(RECORDING)
    for entry in recording["exchanges"]:
        if entry["call"] == "scsi" and entry["cdb"].startswith("46"):
            entry["data"] = feature.hex()
    device = WindowsDevice("windows:recorded", "Drive", r"\\?\cdrom#recorded", 1)
    kernel = RecordedWindowsKernel(recording)
    return WindowsCd(device, kernel.open(device.path), kernel).cd_text


READERS = pytest.mark.parametrize(
    "reader",
    [linux_reader, macos_direct_reader, windows_reader],
    ids=["linux", "macos-direct", "windows"],
)


@READERS
def test_a_cd_text_reader_refusing_the_request_means_no_cd_text(
    reader: Reader,
) -> None:
    assert reader(CD_READ_FEATURE)(CancellationToken()) == EMPTY_CD_TEXT


@READERS
def test_a_refusal_stands_from_a_drive_that_does_not_read_cd_text(
    reader: Reader,
) -> None:
    cd_text = reader(without_cd_text_reading(CD_READ_FEATURE))

    with pytest.raises(DeviceError) as caught:
        cd_text(CancellationToken())
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED


# A failed audio read as each system reports it: Linux passes on the drive's
# sense data, and the Windows CD-ROM class driver turns it into its own error.
AUDIO_FAILURES = {
    # MEDIUM ERROR, unrecovered read error, auto reallocate failed.
    "medium error": ("70000300000000 0a 00000000 1105 0000 0000", 23),
    # ILLEGAL REQUEST, logical block address out of range.
    "address out of range": ("70000500000000 0a 00000000 2100 0000 0000", 27),
}


def failing_linux_audio(sense: bytes) -> Callable[[CancellationToken], bytes]:
    recording = copy.deepcopy(load_recording(LINUX_USB_DVD_RW))
    entry = recorded_exchange(recording, "audio with C2")
    entry.update(status=2, sense=sense.hex())
    reader = LinuxCd(
        3,
        RecordedLinuxIoctl(recording),
        lambda _fd: None,
        max_transfer_bytes=recording["drive"]["transfer_limit_bytes"],
    )
    return lambda token: reader.audio(
        SectorAddress(1000), SectorCount(4), token, c2=True
    )


def failing_windows_audio(number: int) -> Callable[[CancellationToken], bytes]:
    recording: dict[str, Any] = copy.deepcopy(RECORDING)
    recorded_exchange(recording, "audio with C2")["windows_error"] = number
    device = WindowsDevice("windows:recorded", "Drive", r"\\?\cdrom#recorded", 1)
    kernel = RecordedWindowsKernel(recording)
    reader = WindowsCd(device, kernel.open(device.path), kernel)
    return lambda token: reader.audio(
        SectorAddress(1000), SectorCount(4), token, c2=True
    )


@pytest.mark.parametrize("failure", AUDIO_FAILURES)
def test_a_failed_audio_read_means_the_same_on_linux_and_windows(
    failure: str,
) -> None:
    sense, number = AUDIO_FAILURES[failure]
    errors = []
    for read in (
        failing_linux_audio(bytes.fromhex(sense)),
        failing_windows_audio(number),
    ):
        with pytest.raises(DeviceError) as caught:
            read(CancellationToken())
        errors.append((type(caught.value), caught.value.code))

    assert errors[0] == errors[1]
    if failure == "medium error":
        assert errors[0] == (UnrecoveredReadError, DeviceErrorCode.READ_FAILED)
    else:
        assert errors[0] == (DeviceError, DeviceErrorCode.UNSUPPORTED)
