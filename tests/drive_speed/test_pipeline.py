"""Speed changes affect acquisition strategy, never expected PCM or retry budgets."""

import json
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from recovery.jobs import start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceErrorCode
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.drive_speed import (
    CD_RATE_KBPS,
    ControlStatus,
    ProgressEffect,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.outputs.logfile import read_report

from .helpers import SpeedBackend


def job(
    backend: SpeedBackend,
    destination: Path,
    settings: SpeedSettings,
    *,
    mode: OutputMode = OutputMode.TRACKS,
    token: CancellationToken | None = None,
    quality: RecoveryQuality = RecoveryQuality.LOW,
    read_mode: ReadMode = ReadMode.SECURE,
    use_c2: bool = True,
) -> ExtractionJob:
    token = token or CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    drive = drive.with_declared_features(
        SecureSettings(align_reads=False, use_c2=use_c2)
    )
    drive = drive.with_layout(
        replace(
            drive.layout,
            tracks=tuple(
                replace(t, pregap_known=True, indices_complete=True)
                for t in drive.layout.tracks
            ),
        )
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        destination,
        ExtractionSettings(
            use_accuraterip=False,
            read_mode=read_mode,
            secure=SecureSettings(align_reads=False, use_c2=use_c2, quality=quality),
            speed=settings,
        ),
        operation=ExtractionOperation.TEST_COPY,
        output_mode=mode,
    )
    return ExtractionJob(plan, drive, token)


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_requested_speed_remains_selected_without_changing_audio(
    tmp_path: Path, mode: OutputMode
) -> None:
    backend = SpeedBackend()
    engine = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS), mode=mode
    )
    result = start_job(engine.plan, engine.drive, engine.cancel)
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.requests == [8 * CD_RATE_KBPS, 8 * CD_RATE_KBPS]
    assert backend.rate == 8 * CD_RATE_KBPS
    audio = b""
    for path in dict.fromkeys(t.output for t in result.tracks):
        with wave.open(str(path), "rb") as stream:
            audio += stream.readframes(stream.getnframes())
    assert audio == backend.raw
    assert all(
        e.status == ControlStatus.CONFIRMED for e in result.drive_control.changes
    )
    assert result.directory is not None and result.log_path is not None
    saved = json.loads((result.directory / engine.plan.manifest_filename).read_text())
    assert saved["result"]["drive_control"]["changes"][-1]["reason"] == "restore"
    assert "Selected read speed" not in read_report(result.log_path)


def test_slowdown_recovers_within_original_attempt_budget(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.sensitive = True
    result = job(backend, tmp_path, SpeedSettings(reduce_speed=True)).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.requests[-1] is None
    assert (
        min(rate for rate in backend.requests if rate is not None) <= 8 * CD_RATE_KBPS
    )
    assert result.drive_control.evaluations[-1].effect == ProgressEffect.IMPROVED
    assert any(p.recovery.read_errors for t in result.tracks for p in t.passes)
    with wave.open(str(result.tracks[0].output), "rb") as stream:
        assert stream.readframes(stream.getnframes()) == backend.raw[: 4 * 2352]
    assert any(c.reason == SpeedReason.RECOVERY for c in result.drive_control.changes)


def test_disabled_reduction_remains_unresolved(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.sensitive = True
    result = job(backend, tmp_path, SpeedSettings()).run()
    assert result.phase == JobPhase.FAILED
    assert backend.requests == [None, None]


@pytest.mark.parametrize("quality", [RecoveryQuality.LOW, RecoveryQuality.MEDIUM])
def test_continuing_pcm_conflict_slows_before_retry_budget_is_spent(
    tmp_path: Path, quality: RecoveryQuality
) -> None:
    backend = SpeedBackend()
    backend.pcm_conflicts = True
    result = job(
        backend,
        tmp_path,
        SpeedSettings(reduce_speed=True),
        quality=quality,
        use_c2=False,
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert (
        min(rate for rate in backend.requests if rate is not None) <= 8 * CD_RATE_KBPS
    )
    assert backend.requests[-1] is None
    test, copy = result.tracks[0].passes
    # One requested block takes a 16-read round; neighboring blocks still take
    # their ordinary two reads. Scratch overlap commands can include the fault.
    assert len(test.recovery.recovered_ranges) == 1
    assert test.recovery.attempts == copy.recovery.attempts + 14
    assert all(
        p.recovery.read_errors == 0 and p.recovery.c2_marked_frames == 0
        for t in result.tracks
        for p in t.passes
    )
    for track in result.tracks:
        with wave.open(str(track.output), "rb") as stream:
            start = (track.number - 1) * 4 * 2352
            assert (
                stream.readframes(stream.getnframes())
                == backend.raw[start : start + 4 * 2352]
            )


@pytest.mark.parametrize("ignored", [False, True])
def test_unsupported_or_ignored_request_does_not_block_good_audio(
    tmp_path: Path, ignored: bool
) -> None:
    backend = SpeedBackend()
    backend.ignore = ignored
    if not ignored:
        backend.set_error = DeviceErrorCode.UNSUPPORTED
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS)
    ).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert bool([w for w in result.warnings if "speed" in w]) is not ignored
    expected = ControlStatus.UNCHANGED if ignored else ControlStatus.UNAVAILABLE
    assert result.drive_control.changes[0].status == expected


def test_cancel_after_set_restores_using_live_cleanup_token(tmp_path: Path) -> None:
    backend = SpeedBackend()
    token = CancellationToken()
    backend.after_speed = token.cancel
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS), token=token
    ).run()
    assert result.phase == JobPhase.CANCELLED
    assert backend.rate == 8 * CD_RATE_KBPS
    assert backend.requests == [8 * CD_RATE_KBPS, 8 * CD_RATE_KBPS]


def test_media_change_never_restores_speed_on_new_disc(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.after_speed = lambda: setattr(
        backend, "error", DeviceErrorCode.MEDIA_CHANGED
    )
    result = job(
        backend, tmp_path, SpeedSettings(requested_kbps=8 * CD_RATE_KBPS)
    ).run()
    assert result.phase == JobPhase.FAILED
    assert (
        result.failure is not None
        and result.failure.code == DeviceErrorCode.MEDIA_CHANGED.value
    )
    assert backend.requests == [8 * CD_RATE_KBPS]


def test_speed_changes_do_not_establish_fresh_reads(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.fresh = False
    result = job(
        backend,
        tmp_path,
        SpeedSettings(requested_kbps=8 * CD_RATE_KBPS, reduce_speed=True),
    ).run()
    assert result.phase == JobPhase.FAILED
    assert backend.rate == 8 * CD_RATE_KBPS
    assert result.drive_control.available_rates
    assert all(
        not p.recovery.independent_reads for t in result.tracks for p in t.passes
    )


def test_sequential_reading_applies_automatic_without_probing(tmp_path: Path) -> None:
    backend = SpeedBackend()
    backend.rate = 704
    result = job(
        backend,
        tmp_path,
        SpeedSettings(reduce_speed=True),
        read_mode=ReadMode.SEQUENTIAL,
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert backend.requests == [None, None]
    assert backend.rate == 4224
    assert not result.drive_control.available_rates
    assert not any(
        change.reason == SpeedReason.DISCOVERY
        for change in result.drive_control.changes
    )
