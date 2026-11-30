"""Independent failure and scratch-read probes for session speed control."""

import wave
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceErrorCode, ReadBlock
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    ControlStatus,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from .helpers import SpeedBackend, SpeedConnection
from .test_pipeline import job
from .test_spin_up import ClockToken, ScratchReader, warm_up


def test_output_failure_keeps_configured_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_publish(**_kwargs: object) -> None:
        raise OSError("Scripted destination failure")

    monkeypatch.setattr("openaudiocopy.core.jobs.runner.publish_wave", fail_publish)
    backend = SpeedBackend()
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS)
    ).run()

    assert result.phase == JobPhase.FAILED
    assert result.failure is not None and result.failure.code == "output_io"
    assert not result.outputs
    assert backend.rate == 8 * CD_RATE_KBPS
    assert result.drive_control.changes[-1].reason == SpeedReason.RESTORE
    assert result.drive_control.changes[-1].status == ControlStatus.CONFIRMED


def test_failed_restore_preserves_successful_audio_and_reports_failure(
    tmp_path: Path,
) -> None:
    backend = SpeedBackend()
    backend.after_read = lambda: setattr(
        backend, "set_error", DeviceErrorCode.UNSUPPORTED
    )
    result = job(backend, tmp_path, SpeedSettings(reduce_speed=True)).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.rate == 24 * CD_RATE_KBPS
    restoration = result.drive_control.changes[-1]
    assert restoration.reason == SpeedReason.RESTORE
    assert restoration.status == ControlStatus.UNAVAILABLE
    assert any("restored" in warning for warning in result.warnings)
    with wave.open(str(result.tracks[0].output), "rb") as audio:
        assert audio.readframes(audio.getnframes()) == backend.raw[: 4 * 2352]


def test_unknown_initial_rate_is_never_restored_by_guessing(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.query_error = DeviceErrorCode.UNSUPPORTED
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS)
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.requests == [8 * CD_RATE_KBPS, 8 * CD_RATE_KBPS]
    assert result.drive_control.initial is None
    assert result.drive_control.changes[0].status == ControlStatus.UNCONFIRMED
    assert any("could not be determined" in warning for warning in result.warnings)


class DifferentScratchConnection(SpeedConnection):
    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        transfer = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if not c2:
            # Warm-up bytes deliberately disagree with every subsequent secure
            # observation. A successful warm-up must not become another read.
            return AudioTransfer(bytes(len(transfer.data)), fresh=True)
        return transfer


class DifferentScratchBackend(SpeedBackend):
    def connect(
        self, identifier: str, cancel: CancellationToken
    ) -> DifferentScratchConnection:
        connection = DifferentScratchConnection(self)
        self.connections.append(connection)
        return connection


def test_warm_up_audio_never_enters_test_or_copy_results(tmp_path: Path) -> None:
    backend = DifferentScratchBackend()
    result = job(
        backend,
        tmp_path,
        SpeedSettings(requested_kbps=8 * CD_RATE_KBPS, spin_up=True),
        token=ClockToken(),
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.drive_control.spin_up is not None
    assert result.drive_control.spin_up.reads == 8
    rendered = b""
    for track in result.tracks:
        assert len(track.passes) == 2
        assert track.passes[0].digest == track.passes[1].digest
        with wave.open(str(track.output), "rb") as audio:
            rendered += audio.readframes(audio.getnframes())
    assert rendered == backend.raw


class SlowScratchReader(ScratchReader):
    def __init__(self, clock: ClockToken) -> None:
        super().__init__()
        self.clock = clock

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        self.clock.now += 1.8
        return super().read(start, count, cancel, bypass_cache=bypass_cache, c2=c2)


def test_spin_up_does_not_start_a_read_after_wait_reaches_deadline() -> None:
    token = ClockToken()
    reader = SlowScratchReader(token)
    report = warm_up(reader, token, []).report.spin_up

    assert report is not None and report.completed
    assert report.reads == 1
    assert report.seconds == pytest.approx(2.0)
