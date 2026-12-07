"""Examine C2 Feature: the scan's three results, as EAC gives them.

Scripted faults are counted per read command. A scan reads each group once; a
group whose pointers mark part of a byte is followed by AWAY_READS other reads
and one more read of the same group.
"""

from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware.detection.c2_examination import (
    AWAY_READS,
    STEADY_LIMIT,
    C2Examination,
    ExaminationProgress,
    examine_c2,
    marks_part_of_a_byte,
    scan,
)
from openaudiocopy.devices.virtual import (
    FaultKind,
    GeneratedPcm,
    ReadFault,
    VirtualDrive,
    demonstration_drive,
)

# The demonstration disc has 2250 sectors: 93 full groups of 24 and one of 18.
GROUPS = 94
# The reads one marked group costs: its own, the reads away and the second.
MARKED_GROUP_READS = 1 + AWAY_READS + 1


def run_scan(drive: VirtualDrive) -> tuple[C2Examination, int]:
    """The scan's result and the number of read commands it sent."""
    token = CancellationToken()
    with drive.open(drive.layout.media_id) as session:
        result = scan(session, token)
        return result, session.calls


def marked(call: int, *masks: tuple[int, int]) -> ReadFault:
    return ReadFault(call, FaultKind.C2_ERROR, c2_masks=masks)


@pytest.mark.parametrize(
    ("masks", "expected"),
    [
        (bytes(8), False),
        # Both frames of a pointer byte fully marked: the byte is 255.
        (bytes((0xF, 0xF, 0, 0)), False),
        # One audio byte of eight marked.
        (bytes((0x8, 0, 0, 0)), True),
        (bytes((0, 0, 0xF, 0)), True),
        (bytes((0xF, 0xF, 0xF, 0x7)), True),
    ],
)
def test_partly_marked_pointer_bytes(masks: bytes, expected: bool) -> None:
    assert marks_part_of_a_byte(masks) is expected


def test_a_clean_disc_has_no_c2_errors_and_is_read_once() -> None:
    result, calls = run_scan(demonstration_drive(read_latency=0))

    assert result == C2Examination.NONE_FOUND
    assert calls == GROUPS


def test_pointers_that_change_on_the_second_read_are_c2_information() -> None:
    drive = demonstration_drive(read_latency=0, faults=(marked(3, (100, 0x8)),))

    result, calls = run_scan(drive)

    assert result == C2Examination.FOUND
    assert calls == 2 + MARKED_GROUP_READS


def test_pointers_that_never_change_mean_probably_not_c2_capable() -> None:
    # Each marked group is read again with the same mark, and the next group
    # is read right after.
    faults = []
    for place in range(STEADY_LIMIT):
        first = 1 + place * MARKED_GROUP_READS
        faults.append(marked(first, (100, 0x8)))
        faults.append(marked(first + MARKED_GROUP_READS - 1, (100, 0x8)))
    drive = demonstration_drive(read_latency=0, faults=tuple(faults))

    result, calls = run_scan(drive)

    assert result == C2Examination.NOT_CAPABLE
    assert calls == STEADY_LIMIT * MARKED_GROUP_READS


def test_fewer_steady_places_than_the_limit_find_no_c2_errors() -> None:
    faults = (marked(1, (100, 0x8)), marked(MARKED_GROUP_READS, (100, 0x8)))
    drive = demonstration_drive(read_latency=0, faults=faults)

    result, calls = run_scan(drive)

    assert result == C2Examination.NONE_FOUND
    assert calls == GROUPS + MARKED_GROUP_READS - 1


def test_whole_bytes_marked_are_not_an_error_position() -> None:
    drive = demonstration_drive(
        read_latency=0, faults=(marked(1, (100, 0xF), (101, 0xF)),)
    )

    assert run_scan(drive) == (C2Examination.NONE_FOUND, GROUPS)


def test_an_unreadable_group_is_skipped() -> None:
    drive = demonstration_drive(
        read_latency=0, faults=(ReadFault(1, FaultKind.READ_ERROR),)
    )

    assert run_scan(drive) == (C2Examination.NONE_FOUND, GROUPS)


def test_a_drive_without_c2_reads_has_no_matching_read_mode() -> None:
    source = demonstration_drive()
    drive = VirtualDrive(source.layout, GeneratedPcm(), supports_c2=False)

    assert run_scan(drive) == (C2Examination.NO_C2_READS, 0)


def test_progress_counts_every_scanned_sector() -> None:
    drive = demonstration_drive(read_latency=0)
    updates: list[ExaminationProgress] = []

    with drive.open(drive.layout.media_id) as session:
        scan(session, CancellationToken(), progress=updates.append)

    assert len(updates) == GROUPS
    assert updates[-1] == ExaminationProgress(2250, 2250)


def test_cancelling_stops_the_scan() -> None:
    drive = demonstration_drive(read_latency=0)
    token = CancellationToken()

    def cancel_after_first(_update: ExaminationProgress) -> None:
        token.cancel()

    with drive.open(drive.layout.media_id) as session:
        with pytest.raises(JobCancelled):
            scan(session, token, progress=cancel_after_first)
        assert session.calls == 1


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        (Scenario.CLEAN, C2Examination.NONE_FOUND),
        (Scenario.DENSE_ERRORS, C2Examination.FOUND),
        (Scenario.RECOVERABLE, C2Examination.FOUND),
        (Scenario.STEADY_C2, C2Examination.NOT_CAPABLE),
    ],
)
def test_virtual_disc_conditions(
    tmp_path: Path, scenario: Scenario, expected: C2Examination
) -> None:
    workspace = open_workspace(tmp_path / "workspace", album_by_key("quick"), scenario)

    assert examine_c2(workspace.drive, CancellationToken()) == expected
