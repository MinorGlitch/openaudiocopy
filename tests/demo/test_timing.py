"""Drive speeds pace real reads, including faults, cache hits and cancellation."""

import time
import wave
from dataclasses import replace
from pathlib import Path
from threading import Timer

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryPhase,
    RecoveryQuality,
    RecoveryStatus,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.backend import DemoBackend, DemoConnection
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.devices.hardware.service import HardwareService


class MeasuredToken(CancellationToken):
    def __init__(self) -> None:
        super().__init__()
        self.waits: list[float] = []

    def wait(self, seconds: float) -> None:
        self.check()
        self.waits.append(seconds)


def read(
    connection: DemoConnection,
    token: CancellationToken,
    start: int,
    count: int = 30,
    *,
    bypass: bool = False,
) -> bytes:
    return connection.read_audio(
        SectorAddress(start),
        SectorCount(count),
        token,
        bypass_cache=bypass,
        c2=False,
    ).data


@pytest.mark.parametrize(("speed", "audio_seconds"), ((1, 2.0), (4, 0.5)))
def test_two_seconds_of_audio_follow_the_selected_speed(
    speed: int, audio_seconds: float
) -> None:
    backend = DemoBackend(album_by_key("quick"))
    token = MeasuredToken()
    connection = backend.connect(backend.info.identifier, token)
    connection.set_read_speed(speed * CD_RATE_KBPS, token)

    pcm = b"".join(read(connection, token, start) for start in range(400, 550, 30))

    assert len(pcm) == 2 * 44100 * 4
    # One initial seek and four sequential commands accompany two seconds of PCM.
    assert sum(token.waits) == pytest.approx(audio_seconds + 0.008 + 4 * 0.001)


@pytest.mark.parametrize(
    ("scenario", "reported"),
    ((Scenario.SPEED_ROUNDED, 4), (Scenario.SPEED_IGNORED, 24)),
)
def test_timing_uses_the_drive_response_not_the_requested_rate(
    scenario: Scenario, reported: int
) -> None:
    backend = DemoBackend(album_by_key("quick"), scenario)
    token = MeasuredToken()
    connection = backend.connect(backend.info.identifier, token)
    connection.set_read_speed(5 * CD_RATE_KBPS, token)

    read(connection, token, 500)

    assert connection.read_speed(token).current_kbps == reported * CD_RATE_KBPS
    assert sum(token.waits) == pytest.approx(0.4 / reported + 0.008)


def test_cache_hits_skip_rotation_but_partial_hits_and_bypass_do_not() -> None:
    backend = DemoBackend(album_by_key("quick"), Scenario.CACHED)
    token = MeasuredToken()
    connection = backend.connect(backend.info.identifier, token)
    connection.set_read_speed(CD_RATE_KBPS, token)

    original = read(connection, token, 400, 8)
    cached = read(connection, token, 400, 8)
    partial = read(connection, token, 400, 16)
    bypassed = read(connection, token, 400, 16, bypass=True)

    assert cached == original and partial == bypassed
    assert token.waits[1] == 0.0001
    assert token.waits[2] > 0.2 and token.waits[3] > 0.2


def test_failed_read_takes_time_and_lower_speed_recovers_the_same_sector() -> None:
    backend = DemoBackend(album_by_key("quick"), Scenario.SPEED_RECOVERY)
    token = MeasuredToken()
    connection = backend.connect(backend.info.identifier, token)

    with pytest.raises(DeviceError) as caught:
        read(connection, token, 380)
    assert caught.value.code == DeviceErrorCode.READ_FAILED
    assert sum(token.waits) > 0.25

    connection.set_read_speed(8 * CD_RATE_KBPS, token)
    token.waits.clear()
    assert len(read(connection, token, 380)) == 30 * 2352
    assert sum(token.waits) == pytest.approx(0.058)


def test_cancel_interrupts_a_slow_read_before_any_audio_is_returned() -> None:
    backend = DemoBackend(album_by_key("quick"))
    token = CancellationToken()
    connection = backend.connect(backend.info.identifier, token)
    connection.set_read_speed(CD_RATE_KBPS, token)
    timer = Timer(0.05, token.cancel)
    started = time.monotonic()
    timer.start()

    try:
        with pytest.raises(JobCancelled):
            read(connection, token, 400, 64)
        assert time.monotonic() - started < 0.5
        assert not connection.attempts
    finally:
        timer.cancel()
        timer.join()


def test_timed_recovery_keeps_exact_audio_and_emits_visible_retry_progress(
    tmp_path: Path,
) -> None:
    backend = DemoBackend(album_by_key("quick"), Scenario.SPEED_RECOVERY)
    token = MeasuredToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=replace(backend.read_features, quality=RecoveryQuality.HIGH),
            speed=SpeedSettings(reduce_speed=True),
            use_accuraterip=False,
            use_ctdb=False,
        ),
    )
    events: list[JobProgress] = []

    result = ExtractionJob(
        plan, drive, token, ExtractionProgress(plan, events.append)
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.tracks[0].recovery.read_errors > 0
    assert result.tracks[0].recovery.status == RecoveryStatus.RECOVERED
    assert not result.tracks[0].recovery.suspicious_ranges
    assert any(
        event.recovery is not None and event.recovery.phase == RecoveryPhase.REREADING
        for event in events
    )
    assert result.drive_control is not None
    assert any(
        change.reason == SpeedReason.RECOVERY
        and change.reported_kbps is not None
        and change.reported_kbps <= 8 * CD_RATE_KBPS
        for change in result.drive_control.changes
    )
    assert sum(token.waits) > 2
    output = result.outputs[0]
    with wave.open(str(output.path), "rb") as audio:
        actual = audio.readframes(audio.getnframes())
    expected = b"".join(
        backend.source.read(span.source.start, span.source.frames)
        for span in plan.output.files[0].spans
    )
    assert actual == expected
