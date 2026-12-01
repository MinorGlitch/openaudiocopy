"""An EAC drive record's write offset is reported, not applied to any drive."""

import pytest

from openaudiocopy.importing.eac.drives import read_drives
from openaudiocopy.importing.eac.profile_reader import WireField
from openaudiocopy.importing.model import ImportNote


def saved_drive(write_offset: int) -> tuple[WireField, ...]:
    name = b"Example CD-RW".ljust(64, b"\0")
    extras = write_offset.to_bytes(4, "little", signed=True) + bytes(80)
    return (
        WireField("SavedDriveCount", (1).to_bytes(4, "little")),
        WireField("SavedDriveNames", name + bytes(2048 - 64)),
        WireField("SavedDriveRecords", bytes(41)),
        WireField("SavedDriveExtras", extras),
    )


@pytest.mark.parametrize("write_offset", [-30, 6])
def test_saved_write_offset_is_named_in_a_note(
    write_offset: int,
) -> None:
    notes: list[ImportNote] = []

    read_drives(saved_drive(write_offset), notes)

    reported = [note for note in notes if "Write samples offset" in note.message]
    assert len(reported) == 1
    assert reported[0].field == "Example CD-RW"
    assert f"Write samples offset {write_offset:+d} was not imported" in (
        reported[0].message
    )


def test_zero_write_offset_needs_no_note() -> None:
    notes: list[ImportNote] = []

    read_drives(saved_drive(0), notes)

    assert not any("Write samples offset" in note.message for note in notes)
