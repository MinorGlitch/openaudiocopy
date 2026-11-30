"""Automatic rates need not themselves be selectable numeric requests."""

import wave
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.drive_speed import (
    ProgressEffect,
    SpeedReason,
    SpeedSettings,
)
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule

from .helpers import UNREADABLE_READS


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
        CacheRule(CacheMethod.UNCACHED),
        secure,
        selectable_speeds=(704, 1408),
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

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert workspace.backend.speed_requests[-1] is None
    assert set(workspace.backend.speed_requests) <= {None, 704, 1408}
    track = workspace.album.layout.tracks[0]
    first_frame = track.start * FRAMES_PER_SECTOR
    expected = AlbumPcm(workspace.album.layout).read(
        SampleFramePosition(first_frame), SampleFrameCount(track.frames)
    )
    with wave.open(str(result.tracks[0].output), "rb") as output:
        delivered = output.readframes(output.getnframes())

    # The track is read in 20-sector blocks, each by two ordinary commands. The
    # sector that fails above 8x lies 90 sectors in, in the fifth block.
    block_sectors = 20
    block_frames = block_sectors * FRAMES_PER_SECTOR
    damaged = SampleRange(
        SampleFramePosition(first_frame + 4 * block_frames),
        SampleFramePosition(first_frame + 5 * block_frames),
    )
    assert track.frames % block_frames == 0
    ordinary_commands = 2 * (track.frames // block_frames)
    recovery = result.tracks[0].recovery
    assert recovery.reread_ranges == (damaged,)

    if not reduce_speed:
        # No command at the automatic rate returns the sector. Its block fails
        # both ordinary commands and is read sector by sector. Each of the
        # twenty takes two ordinary commands, and the sector that fails them
        # leaves its only round after three failed rereads. It alone is
        # delivered as silence.
        unreadable = SampleRange(
            SampleFramePosition(first_frame + 90 * FRAMES_PER_SECTOR),
            SampleFramePosition(first_frame + 91 * FRAMES_PER_SECTOR),
        )
        assert workspace.backend.speed_requests == [None, None]
        assert recovery.status == RecoveryStatus.SUSPICIOUS
        assert recovery.suspicious_ranges == (unreadable,)
        assert recovery.read_commands == (
            ordinary_commands + 2 * block_sectors + UNREADABLE_READS
        )
        assert recovery.read_errors == 2 + 2 + UNREADABLE_READS
        begin = 90 * FRAMES_PER_SECTOR * 4
        end = 91 * FRAMES_PER_SECTOR * 4
        assert delivered == expected[:begin] + bytes(end - begin) + expected[end:]
        return

    # The automatic rate of 48x is not a numeric choice. Of the tested rates,
    # 1408 is the highest at most half of it. The block's sectors are read
    # there one at a time, twice each, and all of them agree, which is the
    # progress recorded for the reduction.
    changes = result.drive_control.changes
    assert result.drive_control.available_rates == (704, 1408)
    assert [
        change.requested_kbps
        for change in changes
        if change.reason == SpeedReason.RECOVERY
    ] == [1408]
    assert [item.effect for item in result.drive_control.evaluations] == [
        ProgressEffect.IMPROVED
    ]
    assert recovery.status == RecoveryStatus.RECOVERED
    assert recovery.read_commands == ordinary_commands + 2 * block_sectors
    assert recovery.read_errors == 2
    assert not recovery.suspicious_ranges

    # The five clean blocks that follow earn the only higher choice.
    assert [
        change.requested_kbps
        for change in changes
        if change.reason == SpeedReason.ACCELERATION
    ] == [None]
    assert delivered == expected
