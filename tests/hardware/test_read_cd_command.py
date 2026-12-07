"""READ CD addresses the first track's pregap by MSF, as drives accept it."""

import pytest

from openaudiocopy.devices.hardware.mmc_audio import CD_DA, read_cd_command


@pytest.mark.parametrize(
    ("position", "amount", "addresses"),
    [
        (-150, 1, "00 00 00 00 00 01"),
        (-150, 150, "00 00 00 00 02 00"),
        (-46, 2, "00 01 1D 00 01 1F"),
        (-1, 1, "00 01 4A 00 02 00"),
    ],
)
def test_positions_before_zero_use_read_cd_msf(
    position: int, amount: int, addresses: str
) -> None:
    cdb = read_cd_command(
        position, amount, sector_type=CD_DA, main_channel=0x10, subchannel=0
    )

    assert cdb[:3] == bytes.fromhex("B9 04 00")
    assert cdb[3:9] == bytes.fromhex(addresses)
    assert cdb[9:] == bytes.fromhex("10 00 00")


def test_positions_from_zero_use_read_cd() -> None:
    cdb = read_cd_command(75, 2, sector_type=CD_DA, main_channel=0x10, subchannel=1)

    assert cdb == bytes.fromhex("BE 04 00 00 00 4B 00 00 02 10 01 00")
