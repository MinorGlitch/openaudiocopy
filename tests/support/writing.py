"""Virtual recorders, calibration fixtures and audio for writing tests."""

import json
import struct
import wave
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.application.writing.calibration import (
    BurnedCalibrationDisc,
    create_test_disc,
    write_test_disc,
)
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
)
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.core.writing.offset_test_disc import (
    MARKER_BYTE,
    MARKER_SECTOR,
    TEST_FRAMES,
    TEST_SECTORS,
    offset_test_pcm,
)
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.ui.writing.window import WritingWindow


def identity(model: str = "Fixture writer") -> HardwareIdentity:
    return HardwareIdentity(model, "1", "virtual", "tests")


@pytest.fixture
def burned(tmp_path: Path) -> BurnedCalibrationDisc:
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    test = create_test_disc(tmp_path / "tests", identity(), token)
    result = write_test_disc(
        service,
        test,
        backend.media,
        WriteOptions(write_offset=813, verify=True),
        token,
        lambda _: None,
    )
    assert result.result.written
    assert result.result.verification_status == "Not requested"
    assert result.result.report is not None
    report = json.loads(result.result.report.read_text())
    assert report["options"]["write_offset"] == 0
    assert report["options"]["verify"] is False
    return result


class ShiftedTestDisc:
    """EAC's offset test CD as a reader returns it, `shift` samples later.

    The audio is made on demand, so no test reads a whole disc into memory.
    """

    def __init__(self, shift: int, *, damaged: bool = False) -> None:
        self.shift = shift
        # A changed sample right after the marker, inside EAC's search.
        self.damaged = (
            (MARKER_SECTOR * 588 + MARKER_BYTE // 4 + 20 + shift) * 4
            if damaged
            else None
        )

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        first = int(start) - self.shift
        begin = max(first, 0)
        end = min(first + int(count), TEST_FRAMES)
        pcm = bytearray(max(0, begin - first) * 4)
        if end > begin:
            pcm += offset_test_pcm(begin, end - begin)
        pcm += bytes(int(count) * 4 - len(pcm))
        if self.damaged is not None:
            offset = self.damaged - int(start) * 4
            if 0 <= offset < len(pcm):
                pcm[offset] ^= 0x7F
        return bytes(pcm)


def shifted_drive(
    burned: BurnedCalibrationDisc,
    shift: int,
    *,
    damaged: bool = False,
) -> VirtualDrive:
    layout = DiscLayout(
        "written-test",
        (DiscTrack(1, SectorAddress(0), SectorAddress(TEST_SECTORS)),),
        SectorAddress(TEST_SECTORS),
    )
    return VirtualDrive(
        layout, ShiftedTestDisc(shift, damaged=damaged), identifier="virtual:reader"
    )


def writer(qtbot: QtBot, root: Path) -> tuple[WritingWindow, VirtualWriter]:
    backend = VirtualWriter(root / "recorder")
    service = WritingService(backend, root / "jobs", backend.load, backend.reserve)
    window = WritingWindow(service)
    qtbot.addWidget(window)
    window.show()
    window._media(backend.media)
    return window, backend


def wave_file(path: Path, frames: int, value: int = 1223) -> bytes:
    pcm = struct.pack("<hh", value, -value) * frames
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    return pcm
