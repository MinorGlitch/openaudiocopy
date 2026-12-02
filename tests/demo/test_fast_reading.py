"""Fast virtual reads keep audio, faults, cache state and probe timing intact."""

from pathlib import Path

import pytest
from support.drives import WaitRecordingToken

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.backend import DemoBackend
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

# One scenario for each distinct read behaviour at the probed sectors. The 50
# scenarios fall into 15 such groups; the other scenarios only change metadata,
# services or speed handling, and read like one of these. SLOW_REGION reads like
# CACHED but is what fast mode must not slow down, so it stays too.
READ_BEHAVIOURS = (
    Scenario.CLEAN,
    Scenario.RECOVERABLE,
    Scenario.REPEATED_ERRORS,
    Scenario.CORRELATED_ERRORS,
    Scenario.DAMAGED,
    Scenario.CONCEALED,
    Scenario.LOST_POSITION,
    Scenario.SKIPPED_TURN,
    Scenario.UNREADABLE,
    Scenario.MEDIA_CHANGE,
    Scenario.NO_ACCURATE_STREAM,
    Scenario.CACHED,
    Scenario.SLOW_REGION,
    Scenario.GAP_RECOVERABLE,
    Scenario.LEAD_IN,
    Scenario.LEAD_OUT,
)


@pytest.mark.parametrize("scenario", READ_BEHAVIOURS)
@pytest.mark.parametrize("c2", [False, True])
def test_fast_mode_preserves_transfers_and_fault_sequence(
    scenario: Scenario, c2: bool
) -> None:
    album = album_by_key("quick")
    observed: list[list[AudioTransfer | str]] = []
    for fast in (False, True):
        backend = DemoBackend(album, scenario, fast=fast)
        token = WaitRecordingToken()
        connection = backend.connect(backend.info.identifier, token)
        results: list[AudioTransfer | str] = []
        target = (
            90
            if scenario in (Scenario.GAP_RECOVERABLE, Scenario.GAP_UNREADABLE)
            else 390
        )
        for bypass in (False, False, True, False):
            try:
                results.append(
                    connection.read_audio(
                        SectorAddress(target - 2),
                        SectorCount(6),
                        token,
                        bypass_cache=bypass,
                        c2=c2,
                    )
                )
            except DeviceError as error:
                results.append(error.code)
        observed.append(results)
    assert observed[0] == observed[1]


@pytest.mark.parametrize("fast", [False, True])
def test_fast_mode_retains_single_sector_cache_detection_timing(fast: bool) -> None:
    backend = DemoBackend(album_by_key("quick"), Scenario.CACHED, fast=fast)
    token = WaitRecordingToken()
    connection = backend.connect(backend.info.identifier, token)
    for _ in range(2):
        connection.read_audio(
            SectorAddress(400), SectorCount(1), token, bypass_cache=False, c2=False
        )
    cold = 0.008 if fast else 0.008 + 1 / (75 * 24)
    assert token.waits == pytest.approx([cold, 0.0001])


def test_fast_mode_omits_only_bulk_delay() -> None:
    backend = DemoBackend(album_by_key("quick"), fast=True)
    token = WaitRecordingToken()
    connection = backend.connect(backend.info.identifier, token)
    connection.read_audio(
        SectorAddress(400), SectorCount(32), token, bypass_cache=False, c2=True
    )
    assert token.waits == []


@pytest.mark.parametrize("hidden", [False, True])
def test_batched_source_matches_sector_reads_across_gaps(hidden: bool) -> None:
    layout = album_by_key("quick").layout
    source = AlbumPcm(layout, hidden_audio=hidden)
    for track in layout.tracks:
        for first in (track.pregap_start, track.start - 2, track.end - 2):
            expected = b"".join(
                source.read(SampleFramePosition(sector * 588), SampleFrameCount(588))
                for sector in range(first, first + 6)
            )
            assert (
                source.read(SampleFramePosition(first * 588), SampleFrameCount(6 * 588))
                == expected
            )


def test_fast_workspace_test_copy_matches_frozen_service_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.extraction_jobs import run_extraction

    from openaudiocopy.application.layout import discover_drive_layout
    from openaudiocopy.core.jobs.model import JobPhase, PassComparison
    from openaudiocopy.core.models.operation import ExtractionOperation
    from openaudiocopy.core.models.recovery import ReadMode
    from openaudiocopy.core.models.verification import VerificationStatus
    from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
    from openaudiocopy.demo.workspace import open_workspace
    from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
    from openaudiocopy.external.ctdb.provider import CTDBProvider
    from openaudiocopy.external.resources import FetchMode

    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    workspace = open_workspace(
        tmp_path / "workspace", album_by_key("quick"), Scenario.CLEAN
    )
    discovered = discover_drive_layout(workspace.drive, CancellationToken())
    assert discovered.complete
    drive = workspace.drive.with_layout(discovered.layout)
    assert drive.secure_settings is not None
    destination = tmp_path / "audio"
    destination.mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        list(range(1, 7)),
        {},
        destination,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=drive.secure_settings,
            use_accuraterip=True,
            use_ctdb=True,
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    result = run_extraction(
        plan,
        drive,
        CancellationToken(),
        lambda _: None,
        provider=AccurateRipProvider(workspace.resources),
        mode=FetchMode.OFFLINE,
        ctdb_provider=CTDBProvider(workspace.resources),
    )
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert all(track.comparison == PassComparison.MATCH for track in result.tracks)
    assert all(track.output_checked for track in result.tracks)
    assert all(
        read.accuraterip.status == VerificationStatus.VERIFIED
        for track in result.tracks
        for read in track.passes
    )
    assert result.ctdb and all(
        read.status == VerificationStatus.VERIFIED for read in result.ctdb
    )
