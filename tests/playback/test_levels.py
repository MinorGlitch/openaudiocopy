"""Meters describe consumed PCM, independently of display timing and gain."""

import struct

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.playback.buffer import PcmBuffer
from openaudiocopy.core.playback.levels import PlaybackLevels
from openaudiocopy.playback.output_status import LatestOutputStatus
from openaudiocopy.playback.output_worker import OutputRun, OutputWorker
from openaudiocopy.playback.service import PlaybackService

from .test_output_timing import ClockedOutput


def pcm(left: int, right: int, count: int) -> bytes:
    return struct.pack("<hh", left, right) * count


def test_peaks_follow_consumption_instead_of_prefilled_audio() -> None:
    meter = PlaybackLevels()
    meter.append(pcm(100, -200, 441) + pcm(-32768, 32767, 441), 0)
    assert meter.at(0) == (0, 0)
    assert meter.at(441) == (100, 200)
    assert meter.at(441) == (100, 200)
    assert meter.at(882) == (32768, 32767)
    meter.append(pcm(0, 0, 200), 882)
    assert meter.at(1082) == (0, 0)


def test_output_meter_preserves_pcm_and_tracks_device_position(qtbot: QtBot) -> None:
    now = [0.0]
    output = ClockedOutput(lambda: now[0])
    original = pcm(8192, -4096, 22050) + pcm(16384, -32768, 22050)
    buffer = PcmBuffer()
    cancel = CancellationToken()
    buffer.put(original, cancel)
    buffer.finish()
    status = LatestOutputStatus()
    worker = OutputWorker(lambda: output)
    run = OutputRun(1, buffer, cancel, "", 1.0, 44100, status)
    try:
        worker.start(run)
        assert len(output.pcm) == 22050 * 4
        assert status.take_levels() == (0, 0)
        now[0] = 0.25
        worker.pump()
        assert status.take_levels() == (8192, 4096)
        now[0] = 0.75
        worker.pump()
        assert status.take_levels() == (16384, 32768)
        assert output.pcm == original
    finally:
        if worker.run:
            worker.finish("")
    assert status.take_levels() == (0, 0)


def test_short_peaks_survive_between_ui_ticks_and_buffering_clears_them() -> None:
    status = LatestOutputStatus()
    status.update(441, 22050, False, (30000, 100))
    status.update(882, 22050, False, (100, 9000))
    assert status.take_levels() == (30000, 9000)
    assert status.take_levels() == (0, 0)
    status.update(1323, 22050, False, (30000, 30000))
    status.update(22050, 22050, True)
    assert status.take_levels() == (0, 0)


def test_listening_gain_scales_meters_and_defaults_to_unattenuated(
    qtbot: QtBot,
) -> None:
    service = PlaybackService()
    try:
        assert service.volume == 1.0
        service._output_done = False
        service._status.update(441, 22050, False, (16384, 8192))
        assert service.current_levels() == (0.5, 0.25)
        service.set_volume(0.25)
        service._status.update(882, 22050, False, (16384, 8192))
        assert service.current_levels() == pytest.approx((0.125, 0.0625))
        service.set_volume(0.0)
        service._status.update(1323, 22050, False, (32768, 32768))
        assert service.current_levels() == (0.0, 0.0)
    finally:
        service._output_done = True
        assert service.shutdown()
