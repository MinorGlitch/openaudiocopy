"""Warm-up is bounded scratch acquisition, separate from output and agreement."""

import pytest
from support.drive_speed import ScratchReader, SimulatedTimeToken, warm_up

from openaudiocopy.core.control import JobCancelled
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.extraction.sequential import ReadPositionError, ShortReadError


def test_bounded_scratch_reads_move_within_readable_audio() -> None:
    reader = ScratchReader()
    warnings: list[str] = []
    report = warm_up(reader, SimulatedTimeToken(), warnings).report.spin_up
    assert report is not None and report.completed and report.reads == 8
    assert report.seconds == 2
    assert reader.requests[:4] == [(1, 3), (4, 3), (7, 1), (1, 3)]
    assert all(start >= 1 and start + count <= 8 for start, count in reader.requests)
    assert not warnings


def test_warm_up_wait_is_cancellable() -> None:
    reader = ScratchReader()
    with pytest.raises(JobCancelled):
        warm_up(reader, SimulatedTimeToken(cancel_wait=True), [])
    assert len(reader.requests) == 1


def test_scratch_read_failure_leaves_normal_recovery_available() -> None:
    reader = ScratchReader(fault="read")
    warnings: list[str] = []
    report = warm_up(reader, SimulatedTimeToken(), warnings).report.spin_up
    assert report is not None and not report.completed and report.reads == 0
    assert report.detail and warnings


@pytest.mark.parametrize(
    ("fault", "error"),
    [("address", ReadPositionError), ("short", ShortReadError), ("media", DeviceError)],
)
def test_spin_up_does_not_hide_bad_transfers_or_media_changes(
    fault: str, error: type[Exception]
) -> None:
    with pytest.raises(error):
        warm_up(ScratchReader(fault=fault), SimulatedTimeToken(), [])
