"""Warm-up is bounded scratch acquisition, separate from output and agreement."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode, ReadBlock
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.sequential import ReadPositionError, ShortReadError
from openaudiocopy.core.models.drive_speed import SpeedSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware import HardwareService

from .helpers import SpeedBackend


class ClockToken(CancellationToken):
    def __init__(self, *, cancel_wait: bool = False) -> None:
        super().__init__()
        self.now = 0.0
        self.cancel_wait = cancel_wait

    def wait(self, seconds: float) -> None:
        self.now += seconds
        if self.cancel_wait:
            self.cancel()
        self.check()


class ScratchReader:
    def __init__(self, *, fault: str = "") -> None:
        backend = SpeedBackend()
        drive = HardwareService(backend).load(
            backend.info.identifier, CancellationToken()
        )
        self.layout = drive.layout
        self.requests: list[tuple[int, int]] = []
        self.fault = fault

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.requests.append((start, count))
        assert not bypass_cache and not c2
        if self.fault in ("read", "media"):
            code = DeviceErrorCode.READ_FAILED
            if self.fault == "media":
                code = DeviceErrorCode.MEDIA_CHANGED
            raise DeviceError(code, "Scripted spin-up failure")
        block = ReadBlock(
            self.layout.media_id, start, b"\x12\x34\x56\x78" * (588 * count)
        )
        if self.fault == "address":
            return replace(block, start=SectorAddress(start + 1))
        if self.fault == "short":
            return replace(block, pcm=block.pcm[:-4])
        return block


def warm_up(
    reader: ScratchReader, token: ClockToken, warnings: list[str]
) -> DriveControl:
    control = DriveControl(
        reader,
        SpeedSettings(spin_up=True),
        warnings.append,
        clock=lambda: token.now,
    )
    control.warm_up(
        reader, SectorAddress(1), SectorCount(3), token, end=SectorAddress(8)
    )
    return control


def test_bounded_scratch_reads_move_within_readable_audio() -> None:
    reader = ScratchReader()
    warnings: list[str] = []
    report = warm_up(reader, ClockToken(), warnings).report.spin_up
    assert report is not None and report.completed and report.reads == 8
    assert report.seconds == 2
    assert reader.requests[:4] == [(1, 3), (4, 3), (7, 1), (1, 3)]
    assert all(start >= 1 and start + count <= 8 for start, count in reader.requests)
    assert not warnings


def test_warm_up_wait_is_cancellable() -> None:
    reader = ScratchReader()
    with pytest.raises(JobCancelled):
        warm_up(reader, ClockToken(cancel_wait=True), [])
    assert len(reader.requests) == 1


def test_scratch_read_failure_leaves_normal_recovery_available() -> None:
    reader = ScratchReader(fault="read")
    warnings: list[str] = []
    report = warm_up(reader, ClockToken(), warnings).report.spin_up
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
        warm_up(ScratchReader(fault=fault), ClockToken(), [])
