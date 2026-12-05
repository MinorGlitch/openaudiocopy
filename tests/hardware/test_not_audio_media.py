"""A disc without a CD table of contents is named, not reported as a failure."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.media import window_for

from openaudiocopy.application.media import MediaUpdate
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware.mmc_media import Command, read_toc_or_explain

# What a drive answers to READ TOC's full TOC on a disc without one.
REFUSED = DeviceError(DeviceErrorCode.UNSUPPORTED, "SCSI sense 05/24/00")


def drive(profile: int, status: int | None = None) -> Command:
    def command(cdb: bytes, capacity: int, _cancel: CancellationToken) -> bytes:
        if cdb[0] == 0x46:
            return bytes(6) + profile.to_bytes(2, "big")
        if cdb[0] == 0x51 and status is not None:
            return bytes((0, 32, status)) + bytes(capacity - 3)
        raise REFUSED

    return command


def refused() -> bytes:
    raise REFUSED


@pytest.mark.parametrize(
    ("profile", "status", "reason"),
    [
        (0x11, None, "The drive holds a DVD, not an audio CD."),
        (0x41, None, "The drive holds a Blu-ray or HD DVD disc, not an audio CD."),
        (0x09, 0, "The CD in the drive is blank."),
        (
            0x0A,
            1,
            "The CD in the drive has no finished session, so it has no audio yet.",
        ),
    ],
)
def test_the_drive_says_what_it_holds(
    profile: int, status: int | None, reason: str
) -> None:
    with pytest.raises(DeviceError) as raised:
        read_toc_or_explain(refused, drive(profile, status), CancellationToken())

    assert raised.value.code == DeviceErrorCode.NOT_AUDIO
    assert str(raised.value) == reason


def test_other_refusals_stay_as_they_were() -> None:
    # A finished CD whose TOC is refused is a real failure to report.
    with pytest.raises(DeviceError) as raised:
        read_toc_or_explain(refused, drive(0x08, 2), CancellationToken())
    assert raised.value is REFUSED

    def broken() -> bytes:
        raise DeviceError(DeviceErrorCode.READ_FAILED, "SCSI sense 03/11/00")

    with pytest.raises(DeviceError, match="03/11/00"):
        read_toc_or_explain(broken, drive(0x09, 0), CancellationToken())


def test_the_window_names_a_blank_cd_and_keeps_its_tray_button(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    monitor = window.controller.media

    monitor._changed(
        MediaUpdate(
            error=DeviceErrorCode.NOT_AUDIO, message="The CD in the drive is blank."
        )
    )

    assert window.profiles.notice.text() == "The CD in the drive is blank."
    assert not monitor.check_failed
    assert monitor.media_present is True
    assert window.controller.audio_drive is None
