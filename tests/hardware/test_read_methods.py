"""Every read method's command bytes, and the choices that select them."""

import pytest

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.models.read_command import (
    ReadCommand,
    ReadMethod,
)
from openaudiocopy.devices.hardware.read_commands import (
    Addressing,
    BlockMode,
    audio_command,
    audio_density,
    block_mode,
    mode_select,
    mode_sense_command,
)


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        (ReadMethod.MMC_1, "BE 04 00 00 00 4B 00 00 02 10 00 00"),
        (ReadMethod.MMC_2, "BE 00 00 00 00 4B 00 00 02 10 00 00"),
        (ReadMethod.MMC_3, "BE 04 00 00 00 4B 00 00 02 F8 00 00"),
        (ReadMethod.MMC_4, "BE 00 00 00 00 4B 00 00 02 F8 00 00"),
        (ReadMethod.READ_10, "28 00 00 00 00 4B 00 00 02 00"),
        (ReadMethod.DENSITY_2, "28 00 00 00 00 4B 00 00 02 00"),
        (ReadMethod.D4_10, "D4 00 00 00 00 4B 00 00 02 00"),
        (ReadMethod.D5, "D5 00 00 00 00 4B 00 00 02 00"),
        (ReadMethod.D4_12, "D4 00 00 00 00 4B 00 00 00 02 00 00"),
        (ReadMethod.D8, "D8 00 00 00 00 4B 00 00 00 02 00 00"),
    ],
)
def test_each_method_reads_two_sectors_from_75(
    method: ReadMethod, expected: str
) -> None:
    assert audio_command(method, 75, 2) == bytes.fromhex(expected)


def test_read_cd_adds_c2_pointers_and_other_methods_refuse_them() -> None:
    assert audio_command(ReadMethod.MMC_3, 0, 1, c2=True)[9] == 0xFA

    with pytest.raises(DeviceError) as caught:
        audio_command(ReadMethod.D8, 0, 1, c2=True)
    assert caught.value.code == DeviceErrorCode.UNSUPPORTED


def test_read_cd_before_zero_uses_msf_unless_told_otherwise() -> None:
    msf = audio_command(ReadMethod.MMC_1, -2, 2)
    lba = audio_command(ReadMethod.MMC_1, -2, 2, addressing=Addressing.LBA)

    assert msf[:9] == bytes.fromhex("B9 04 00 00 01 49 00 02 00")
    assert lba[:9] == bytes.fromhex("BE 04 FF FF FF FE 00 00 02")


def test_other_methods_send_negative_addresses_in_twos_complement() -> None:
    assert audio_command(ReadMethod.D8, -2, 2)[2:6] == bytes.fromhex("FF FF FF FE")


def test_density_switch_reads_and_writes_the_block_descriptor() -> None:
    reply = bytes.fromhex("00 0E 00 00 00 00 00 08 01 00 00 00 00 00 08 00")

    assert block_mode(reply) == BlockMode(density=1, block_length=2048)
    assert mode_sense_command(0x01) == bytes.fromhex("5A 00 01 00 00 00 00 00 10 00")
    cdb, parameters = mode_select(BlockMode(0x82, 2352))
    assert cdb == bytes.fromhex("55 10 00 00 00 00 00 00 10 00")
    assert parameters == bytes.fromhex(
        "00 00 00 00 00 00 00 08 82 00 00 00 00 00 09 30"
    )


@pytest.mark.parametrize(
    ("method", "current", "expected"),
    [
        (ReadMethod.DENSITY_1, 0, 0x04),
        (ReadMethod.DENSITY_2, 0, 0x00),
        (ReadMethod.DENSITY_3, 6, 0x82),
        (ReadMethod.DENSITY_1, 0x81, 0x82),
        (ReadMethod.DENSITY_2, 0x20, 0x20),
    ],
)
def test_density_methods_choose_the_audio_density(
    method: ReadMethod, current: int, expected: int
) -> None:
    assert audio_density(method, current) == expected


def test_autodetect_keeps_vendor_commands_last_and_only_when_allowed() -> None:
    standard = ReadCommand.AUTODETECT.candidates(vendor=False)
    everything = ReadCommand.AUTODETECT.candidates(vendor=True)

    assert not any(method.vendor for method in standard)
    assert everything[: len(standard)] == standard
    assert everything[len(standard) :] == (
        ReadMethod.D4_10,
        ReadMethod.D4_12,
        ReadMethod.D5,
        ReadMethod.D8,
    )


def test_a_chosen_vendor_command_is_used_as_chosen() -> None:
    assert ReadCommand.D4.candidates(vendor=False) == (
        ReadMethod.D4_10,
        ReadMethod.D4_12,
    )
