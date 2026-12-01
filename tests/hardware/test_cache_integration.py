"""Configured reads feed recovery and fixed AccurateRip expectations."""

import json
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.native_harness import LinuxHarness, WindowsHarness
from support.scripted_drive import CachedBackend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.recovery import ReadMode, RecoveryStatus, SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import (
    CacheMethod,
    CacheRule,
)
from openaudiocopy.devices.hardware.probe import observe_cache
from openaudiocopy.ui.workflows.hardware import HardwareDialog


@pytest.mark.parametrize("capacity", [1, 3, 12])
def test_cache_displacement_recovery_preserves_original_accuraterip_results(
    tmp_path: Path, capacity: int
) -> None:
    backend = CachedBackend(capacity=capacity, read_ahead=1)
    backend.corrupt_first.add(0)
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule())
    )
    reference = json.loads(
        (Path(__file__).parents[1] / "fixtures/accuraterip/extraction.json").read_text()
    )["discs"][0]
    response = tmp_path / "accuraterip.bin"
    response.write_bytes(bytes.fromhex(reference["response_hex"]))
    settings = ExtractionSettings(read_mode=ReadMode.SECURE)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2, 3],
        {},
        tmp_path,
        settings,
        accuraterip_file=response,
    )
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == JobPhase.COMPLETED
    assert result.tracks[0].recovery.status == RecoveryStatus.RECOVERED
    decoded = []
    for path in sorted(tmp_path.rglob("*.wav")):
        with wave.open(str(path)) as stream:
            decoded.append(stream.readframes(stream.getnframes()))
    assert b"".join(decoded) == backend.raw
    for track, expected in zip(result.tracks, reference["checksums"], strict=True):
        assert track.accuraterip.status == VerificationStatus.VERIFIED
        assert [
            (match.version, match.checksum) for match in track.accuraterip.matches
        ] == [
            (1, expected["v1"]),
            (2, expected["v2"]),
        ]
    assert all(connection.closed for connection in backend.connections)


def test_required_cache_handling_is_checked_before_extraction(tmp_path: Path) -> None:
    backend = CachedBackend()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, CancellationToken())
        .with_cache_rule(backend.cache_rule())
    )
    with pytest.raises(ValueError, match="requires cache displacement"):
        make_plan(
            drive.info,
            drive.layout,
            [1],
            {},
            tmp_path,
            ExtractionSettings(
                read_mode=ReadMode.SECURE, secure=SecureSettings(bypass_cache=False)
            ),
        )
    assert backend.log == []


def test_configured_uncached_path_supplies_fresh_acquisitions_without_extra_reads() -> (
    None
):
    backend = CachedBackend(capacity=0)
    token = CancellationToken()
    drive = (
        HardwareService(backend)
        .load(backend.info.identifier, token)
        .with_cache_rule(backend.cache_rule(method=CacheMethod.UNCACHED))
    )
    assert drive.info.supports_fresh_reads and not drive.info.requires_cache_bypass
    with drive.open(drive.layout.media_id) as session:
        for number in (1, 2):
            block = session.read(SectorAddress(10), SectorCount(1), token)
            assert block.fresh and block.acquisition_id == number
    assert backend.log == [(10, 1), (10, 1)] and backend.physical_reads[10] == 2


@pytest.mark.parametrize("factory", [LinuxHarness, WindowsHarness])
def test_native_adapters_use_shared_policy_without_native_cache_commands(
    factory: type[LinuxHarness | WindowsHarness], tmp_path: Path
) -> None:
    fixture = factory()
    if isinstance(fixture, LinuxHarness):
        fixture.devices[0] = replace(fixture.devices[0], firmware="1.0")
    token = CancellationToken()
    loaded = HardwareService(fixture.backend).load(fixture.devices[0].identifier, token)
    assert loaded.identity is not None and not loaded.info.supports_fresh_reads
    drive = loaded.with_cache_rule(
        CacheRule(
            CacheMethod.DISPLACE, SectorCount(1), max_read_sectors=SectorCount(4)
        ),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE),
    )
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == JobPhase.COMPLETED
    decoded = []
    for path in sorted(tmp_path.rglob("*.wav")):
        with wave.open(str(path)) as stream:
            decoded.append(stream.readframes(stream.getnframes()))
    assert b"".join(decoded) == fixture.raw
    assert len(fixture.opened) == len(fixture.closed)


def test_timing_probe_can_observe_agreement_without_granting_freshness() -> None:
    backend = CachedBackend()
    token = CancellationToken()
    service = HardwareService(backend)
    drive = service.load(backend.info.identifier, token)
    ticks = iter(i * 0.001 for i in range(100))
    report = observe_cache(
        drive,
        token,
        eviction_sectors=SectorCount(3),
        rounds=2,
        clock=lambda: next(ticks),
    )
    assert report.agrees and len(report.observations) == 6
    assert report.identity == drive.identity
    assert "do not validate" in report.summary
    assert not service.load(backend.info.identifier, token).info.supports_fresh_reads
    assert all(connection.closed for connection in backend.connections)


def test_probe_button_runs_without_loading_or_configuring_the_drive(
    qtbot: QtBot,
) -> None:
    backend = CachedBackend()
    dialog = HardwareDialog(HardwareService(backend))
    qtbot.addWidget(dialog)
    qtbot.waitUntil(dialog.probe_button.isEnabled)
    dialog.probe_button.click()
    qtbot.waitUntil(lambda: not dialog.busy and "observations" in dialog.status.text())
    assert "do not validate" in dialog.status.text()
    assert dialog.selected_drive is None and dialog.load_button.isEnabled()
    assert all(connection.closed for connection in backend.connections)
    dialog.reject()
