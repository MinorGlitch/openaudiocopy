"""A drive that reads CD-Text and rejects the request has found no CD-Text."""

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.devices.hardware.mmc_metadata import (
    EMPTY_CD_TEXT,
    Command,
    read_cd_text,
)


def refuse(size: int, cancel: CancellationToken) -> bytes:
    raise DeviceError(DeviceErrorCode.UNSUPPORTED, "SCSI sense 05/24/00")


def configuration(cd_text: bool) -> Command:
    def command(cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        assert cdb[0] == 0x46 and cdb[2:4] == b"\x00\x1e"
        feature = b"\x00\x1e\x09\x04" + bytes([int(cd_text) | 2, 0, 0, 0])
        return bytes(8) + feature

    return command


def test_a_drive_that_reads_cd_text_reports_a_disc_without_it() -> None:
    data = read_cd_text(refuse, CancellationToken(), command=configuration(True))

    assert data == EMPTY_CD_TEXT


@pytest.mark.parametrize("command", [configuration(False), None])
def test_without_declared_cd_text_the_refusal_stands(command: Command | None) -> None:
    with pytest.raises(DeviceError) as caught:
        read_cd_text(refuse, CancellationToken(), command=command)
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED
