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
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.writing.calibration import (
    TEST_FRAMES,
    TEST_SECTORS,
    WINDOW_STARTS,
)
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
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


def shifted_drive(
    burned: BurnedCalibrationDisc,
    shift: int,
    *,
    damaged: bool = False,
) -> VirtualDrive:
    with wave.open(str(burned.test.project.sources[0].audio.path), "rb") as source:
        original = source.readframes(TEST_FRAMES)
    if shift >= 0:
        pcm = (bytes(shift * 4) + original)[: len(original)]
    else:
        pcm = original[-shift * 4 :] + bytes(-shift * 4)
    if damaged:
        changed = bytearray(pcm)
        for start in WINDOW_STARTS:
            changed[(start + shift) * 4] ^= 0x7F
        pcm = bytes(changed)
    layout = DiscLayout(
        "written-test",
        (DiscTrack(1, SectorAddress(0), SectorAddress(TEST_SECTORS)),),
        SectorAddress(TEST_SECTORS),
    )
    return VirtualDrive(layout, MemoryPcm(pcm), identifier="virtual:reader")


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
