"""The virtual workspace exercises production adapters without internet access."""

import wave
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.calibration import measure_offset
from openaudiocopy.application.extraction import extract
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, SecureSettings
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import ALBUMS, Album, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Request, TransportError
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.logfile import read_report


@pytest.mark.parametrize("album", ALBUMS, ids=lambda album: album.key)
def test_disc_discovery_uses_real_toc_and_subchannel(
    tmp_path: Path, album: Album
) -> None:
    workspace = open_workspace(tmp_path, album, Scenario.CLEAN)
    assert not workspace.drive.layout.gaps_known
    result = discover_drive_layout(workspace.drive, CancellationToken())
    assert result.complete, result.issues
    assert result.layout.tracks == album.layout.tracks
    assert result.layout.sessions == album.layout.sessions
    provider = AccurateRipProvider(workspace.resources)
    database = provider.lookup(
        disc_id(result.layout), CancellationToken(), FetchMode.OFFLINE
    )
    assert database.status == LookupStatus.AVAILABLE
    assert database.database is not None
    calibration = measure_offset(
        workspace.drive, database.database, CancellationToken()
    )
    assert all(t.candidates == (0,) for t in calibration.tracks)


def test_full_album_is_realistic_and_pcm_is_random_access() -> None:
    album = ALBUMS[0]
    assert len(album.seconds) == 12
    assert sum(album.seconds) == 3227
    source = AlbumPcm(album.layout)
    start = SampleFramePosition(album.layout.tracks[1].start * 588 - 200)
    whole = source.read(start, SampleFrameCount(1000))
    chunks = source.read(start, SampleFrameCount(307)) + source.read(
        SampleFramePosition(start + 307),
        SampleFrameCount(693),
    )
    assert chunks == whole
    assert whole[:800] == bytes(800)
    assert any(whole[800:])


@pytest.mark.parametrize(
    "scenario",
    [
        Scenario.CLEAN,
        Scenario.RECOVERABLE,
        Scenario.DENSE_ERRORS,
        Scenario.REPEATED_ERRORS,
        Scenario.CORRELATED_ERRORS,
        Scenario.CORRELATED_REPAIR,
        Scenario.MIXED_CONFLICTS_REPAIR,
        Scenario.DENSE_CONFLICTS,
        Scenario.CORRELATED_ORDERING,
        Scenario.DAMAGED,
    ],
)
def test_extraction_and_repair_use_actual_pcm_and_service_records(
    tmp_path: Path,
    scenario: Scenario,
) -> None:
    workspace = open_workspace(tmp_path / "workspace", ALBUMS[1], scenario)
    token = CancellationToken()
    discovered = discover_drive_layout(workspace.drive, token)
    drive = workspace.drive.with_layout(discovered.layout)
    ar = AccurateRipProvider(workspace.resources)
    ctdb = CTDBProvider(workspace.resources)
    (tmp_path / "output").mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        list(range(1, 7)),
        {},
        tmp_path / "output",
        ExtractionSettings(
            use_accuraterip=True,
            use_ctdb=True,
            allow_ctdb_repair=True,
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(
                align_reads=False,
                use_c2=scenario
                in (
                    Scenario.CLEAN,
                    Scenario.RECOVERABLE,
                    Scenario.REPEATED_ERRORS,
                    Scenario.DAMAGED,
                ),
            ),
        ),
        output_mode=OutputMode.IMAGE,
        create_cue=True,
    )
    result = extract(
        plan, drive, token, lambda _: None, ar, FetchMode.OFFLINE, ctdb_provider=ctdb
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.ctdb) == 1
    if scenario in (
        Scenario.DAMAGED,
        Scenario.REPEATED_ERRORS,
        Scenario.CORRELATED_ERRORS,
        Scenario.CORRELATED_REPAIR,
        Scenario.MIXED_CONFLICTS_REPAIR,
        Scenario.DENSE_CONFLICTS,
        Scenario.CORRELATED_ORDERING,
    ):
        assert result.ctdb[0].status == VerificationStatus.MISMATCH
        assert result.repair_audio is not None
        assert result.ctdb[0].localization
        if scenario not in (
            Scenario.CORRELATED_REPAIR,
            Scenario.MIXED_CONFLICTS_REPAIR,
        ):
            assert any(track.differences for track in result.ctdb[0].tracks)
        assert result.log_path is not None
        original_log = result.log_path.read_bytes()
        report = read_report(result.log_path)
        if scenario in (
            Scenario.CORRELATED_ERRORS,
            Scenario.CORRELATED_REPAIR,
            Scenario.MIXED_CONFLICTS_REPAIR,
            Scenario.DENSE_CONFLICTS,
        ):
            assert result.tracks[0].recovery.conflicting_read_ranges
            assert result.tracks[0].accuraterip.status == VerificationStatus.MISMATCH
            assert "Recovery selected between conflicting drive values" in report
            assert "Read agreement alone does not establish accuracy" in report
        assert "Track | CTDB Status" in report
        if scenario in (Scenario.CORRELATED_ORDERING, Scenario.MIXED_CONFLICTS_REPAIR):
            assert result.tracks[0].recovery.conflicting_order_ranges
            assert "Drive reads gave conflicting sample-order evidence" in report
            assert result.tracks[0].accuraterip.status == VerificationStatus.MISMATCH
        if scenario not in (
            Scenario.CORRELATED_REPAIR,
            Scenario.MIXED_CONFLICTS_REPAIR,
        ):
            assert "differs in" in report.lower()
        context = prepare_repair(plan, result, ctdb, FetchMode.OFFLINE, token)
        if scenario == Scenario.DENSE_CONFLICTS:
            sector = drive.layout.tracks[0].start + 20
            conflicts = result.tracks[0].recovery.conflicting_read_ranges
            assert all(
                any(
                    span.start <= sector * 588 + word // 2 < span.end
                    for span in conflicts
                )
                for word in range(101, 801, 4)
            )
        if scenario == Scenario.CORRELATED_REPAIR:
            with pytest.raises(ValueError, match="could not be established"):
                assess_repair(
                    replace(context, erasures=(), uncertain=()),
                    1,
                    ctdb,
                    FetchMode.OFFLINE,
                    token,
                )
        if scenario == Scenario.MIXED_CONFLICTS_REPAIR:
            with pytest.raises(ValueError, match="could not be established"):
                assess_repair(
                    replace(
                        context,
                        erasures=(*context.erasures, *context.uncertain),
                        uncertain=(),
                    ),
                    1,
                    ctdb,
                    FetchMode.OFFLINE,
                    token,
                )
        proposal = assess_repair(context, 1, ctdb, FetchMode.OFFLINE, token)
        if scenario in (Scenario.CORRELATED_REPAIR, Scenario.MIXED_CONFLICTS_REPAIR):
            assert len(proposal.repair.corrections) == 9
        elif scenario == Scenario.DENSE_CONFLICTS:
            assert len(proposal.repair.corrections) == 175
        repaired = apply_repair(proposal, token)
        outputs = repaired.outputs
        assert result.log_path.read_bytes().startswith(original_log)
    else:
        assert result.ctdb[0].status == VerificationStatus.VERIFIED
        assert all(
            t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
        )
        outputs = result.outputs
    assert len(outputs) == 1
    with wave.open(str(outputs[0].path)) as stream:
        frames = stream.getnframes()
        pcm = stream.readframes(frames)
    expected = AlbumPcm(ALBUMS[1].layout).read(
        SampleFramePosition(0),
        SampleFrameCount(frames),
    )
    assert pcm == expected


@pytest.mark.parametrize(
    "scenario,status",
    [
        (Scenario.ABSENT, LookupStatus.ABSENT),
        (Scenario.UNAVAILABLE, LookupStatus.UNAVAILABLE),
    ],
)
def test_service_failures_and_network_isolation(
    tmp_path: Path, scenario: Scenario, status: LookupStatus
) -> None:
    workspace = open_workspace(tmp_path, ALBUMS[1], scenario)
    provider = AccurateRipProvider(workspace.resources)
    for mode in (FetchMode.OFFLINE, FetchMode.REFRESH):
        result = provider.lookup(
            disc_id(workspace.drive.layout), CancellationToken(), mode
        )
        assert result.status == status
    with pytest.raises(TransportError, match="No bundled response"):
        workspace.resources.get(
            "new-service",
            Request("https://example.com", 100),
            CancellationToken(),
            mode=FetchMode.ONLINE,
            validate=lambda _: None,
        )


@pytest.mark.parametrize("scenario", [Scenario.UNREADABLE, Scenario.MEDIA_CHANGE])
def test_device_failures_reach_the_extraction_result(
    tmp_path: Path, scenario: Scenario
) -> None:
    workspace = open_workspace(tmp_path / "workspace", ALBUMS[1], scenario)
    plan = make_plan(
        workspace.drive.info,
        workspace.drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=False),
    )
    result = extract(
        plan,
        workspace.drive,
        CancellationToken(),
        lambda _: None,
        None,
        FetchMode.OFFLINE,
    )
    assert result.phase == JobPhase.FAILED
    assert result.failure is not None
    assert not result.outputs


def test_cache_detection_configures_and_persists_the_simulated_drive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openaudiocopy.core.models.units import SectorAddress, SectorCount
    from openaudiocopy.devices.hardware.detection.model import (
        DriveOptions,
        DriveRecord,
        Outcome,
    )
    from openaudiocopy.devices.hardware.detection.run import detect
    from openaudiocopy.devices.hardware.detection.strategy import configure

    workspace = open_workspace(tmp_path, ALBUMS[1], Scenario.CACHED)
    token = CancellationToken()
    now = 0.0

    def elapsed(seconds: float) -> None:
        nonlocal now
        now += seconds

    monkeypatch.setattr(token, "wait", elapsed)
    result = detect(workspace.drive, token, clock=lambda: now)
    assert result.cache.caching.outcome == Outcome.YES, result.cache
    assert result.cache.rule is not None
    assert result.cache.rule.eviction_sectors > 16
    assert result.accurate_stream.outcome == Outcome.YES
    assert result.c2_support.outcome == Outcome.YES
    assert result.c2_reliable.outcome == Outcome.INCONCLUSIVE
    record = DriveRecord(result, DriveOptions())
    workspace.capabilities.save(record)
    drive = configure(workspace.drive, record)
    assert drive.secure_settings is not None and drive.secure_settings.bypass_cache
    assert drive.secure_settings.use_c2
    with drive.open(drive.layout.media_id, cancel=token) as session:
        first = session.read(
            SectorAddress(500), SectorCount(1), token, bypass_cache=True, c2=True
        )
        second = session.read(
            SectorAddress(500), SectorCount(1), token, bypass_cache=True, c2=True
        )
    assert first.fresh and second.fresh
    assert first.c2_masks is not None and second.c2_masks is not None
    assert first.acquisition_id != second.acquisition_id
    reloaded = open_workspace(tmp_path, ALBUMS[1], Scenario.CACHED)
    assert reloaded.drive.secure_settings == drive.secure_settings
