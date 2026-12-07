"""An EAC drive record's read command, Big Endian and Swap channels are imported."""

import pytest

from openaudiocopy.core.models.read_command import ReadCommand
from openaudiocopy.importing.eac.drives import read_drives
from openaudiocopy.importing.eac.profile_reader import WireField
from openaudiocopy.importing.model import ImportNote


def saved_drive(command: int, *, big_endian: int, swap: int) -> tuple[WireField, ...]:
    record = bytearray(41)
    record[29:31] = big_endian.to_bytes(2, "little")
    record[33:35] = swap.to_bytes(2, "little")
    record[37:39] = command.to_bytes(2, "little", signed=True)
    name = b"Example CD-RW".ljust(64, b"\0")
    return (
        WireField("SavedDriveCount", (1).to_bytes(4, "little")),
        WireField("SavedDriveNames", name + bytes(2048 - 64)),
        WireField("SavedDriveRecords", bytes(record)),
        WireField("SavedDriveExtras", bytes(84)),
    )


@pytest.mark.parametrize(
    ("index", "command"),
    [(0, ReadCommand.AUTODETECT), (4, ReadCommand.D8), (9, ReadCommand.MMC_3)],
)
def test_the_read_command_is_its_place_in_eacs_list(
    index: int, command: ReadCommand
) -> None:
    notes: list[ImportNote] = []

    (drive,) = read_drives(saved_drive(index, big_endian=1, swap=0), notes)

    assert drive.settings.values["drive/read/command"] == command.value
    assert drive.settings.values["drive/read/big_endian"] is True
    assert drive.settings.values["drive/read/swap_channels"] is False


def test_an_unknown_read_command_is_left_unchanged_with_a_note() -> None:
    notes: list[ImportNote] = []

    (drive,) = read_drives(saved_drive(13, big_endian=0, swap=1), notes)

    assert "drive/read/command" not in drive.settings.values
    assert drive.settings.values["drive/read/swap_channels"] is True
    assert any("Unsupported read command" in note.message for note in notes)
