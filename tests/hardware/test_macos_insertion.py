"""Only an owned, verified media handoff preserves a loaded insertion."""

from dataclasses import replace

import pytest

from openaudiocopy.devices.hardware.macos.insertion import Insertions
from openaudiocopy.devices.hardware.macos.registry import RegistryDrive


def test_verified_release_keeps_logical_generation_across_repeated_sessions() -> None:
    insertions = Insertions()
    drive = RegistryDrive("macos:1", "Reader", "disk4", "100", "v1")
    assert insertions.generation(drive) == "100"

    for generation in range(101, 106):
        insertions.released(drive, generation)
        drive = replace(drive, generation=str(generation))
        assert insertions.generation(drive) == "100"


@pytest.mark.parametrize("change", ["replacement", "firmware", "removal", "disconnect"])
def test_external_changes_invalidate_a_previous_handoff(change: str) -> None:
    insertions = Insertions()
    drive = RegistryDrive("macos:1", "Reader", "disk4", "100", "v1")
    insertions.generation(drive)
    insertions.released(drive, 101)
    drive = replace(drive, generation="101")
    assert insertions.generation(drive) == "100"

    if change == "replacement":
        drive = replace(drive, generation="102")
    elif change == "firmware":
        drive = replace(drive, firmware="v2")
    elif change == "removal":
        assert insertions.generation(replace(drive, generation=None)) is None
    else:
        insertions.disconnected(set())

    assert insertions.generation(drive) == drive.generation


@pytest.mark.parametrize("replacement", [None, 102])
def test_failed_or_stale_release_cannot_preserve_a_replacement(
    replacement: int | None,
) -> None:
    insertions = Insertions()
    old = RegistryDrive("macos:1", "Reader", "disk4", "100", "v1")
    insertions.generation(old)
    new = replace(old, generation="101")
    assert insertions.generation(new) == "101"

    insertions.released(old, replacement)
    assert insertions.generation(new) == "101"


def test_unverified_close_forgets_previous_generation_mapping() -> None:
    insertions = Insertions()
    drive = RegistryDrive("macos:1", "Reader", "disk4", "100", "v1")
    insertions.generation(drive)
    insertions.released(drive, 101)
    drive = replace(drive, generation="101")
    insertions.released(drive, None)
    assert insertions.generation(drive) == "101"
