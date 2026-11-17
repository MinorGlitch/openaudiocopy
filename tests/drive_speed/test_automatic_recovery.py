"""Automatic rates need not themselves be selectable numeric requests."""

import wave
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.speed_policy import RecoverySpeedPolicy
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.drive_speed import SpeedReason, SpeedSettings
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

from .test_adaptive_policy import clean, observation


@pytest.mark.parametrize("rates", [(1765,), (1765, 2823)])
def test_recovery_only_requests_confirmed_rates_below_automatic(
    rates: tuple[int, ...],
) -> None:
    policy = RecoverySpeedPolicy(4234, rates)
    assert policy.enabled
    policy.observe(observation(1))
    first = policy.observe(observation(2))
    assert first is not None and first.expected_kbps == max(rates)
    policy.applied(first, first.expected_kbps)

    policy.observe(observation(3))
    lower = policy.observe(observation(4))
    if len(rates) > 1:
        assert lower is not None and lower.expected_kbps == min(rates)
        policy.applied(lower, lower.expected_kbps)
    else:
        assert lower is None

    policy.observe(observation(16, accepted=True, deficit=0, unresolved=0))
    clean(policy, 1, 100)
    clean(policy, 101, 100)
    assert policy.current == max(rates)
    assert 4234 not in policy.rates


def test_no_confirmed_lower_rate_cannot_enable_slowdown() -> None:
    policy = RecoverySpeedPolicy(1765, (2823,))
    assert not policy.enabled
    assert policy.observe(observation(2)) is None


@pytest.mark.parametrize("reduce_speed", [False, True])
def test_virtual_recovery_with_cache_tested_rates_below_automatic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reduce_speed: bool,
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.SPEED_RECOVERY
    )
    secure = SecureSettings(quality=RecoveryQuality.LOW, bypass_cache=False)
    drive = workspace.drive.with_read_features(
        CacheRule(CacheMethod.UNCACHED, tested_speeds=(None, 704, 1408)),
        secure,
    )
    destination = tmp_path / "output"
    destination.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        destination,
        ExtractionSettings(
            use_accuraterip=False,
            use_ctdb=False,
            read_mode=ReadMode.SECURE,
            secure=secure,
            speed=SpeedSettings(reduce_speed=reduce_speed),
        ),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert workspace.backend.speed_requests[-1] is None
    assert set(workspace.backend.speed_requests) <= {None, 704, 1408}
    if not reduce_speed:
        assert result.phase == JobPhase.FAILED
        assert result.failure is not None
        assert result.failure.code == "unresolved_audio"
        return

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.drive_control.available_rates == (704, 1408)
    assert any(
        change.reason == SpeedReason.RECOVERY for change in result.drive_control.changes
    )
    assert any(
        change.reason == SpeedReason.ACCELERATION and change.requested_kbps is None
        for change in result.drive_control.changes
    )
    track = workspace.album.layout.tracks[0]
    expected = AlbumPcm(workspace.album.layout).read(
        SampleFramePosition(track.start * 588), SampleFrameCount(track.frames)
    )
    with wave.open(str(result.tracks[0].output), "rb") as output:
        assert output.readframes(output.getnframes()) == expected
