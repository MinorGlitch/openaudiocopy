"""Secure extraction through the actual virtual-workspace UI configuration."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.core.jobs.model import JobPhase, PassStatus
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import ReadMode, RecoveryStatus
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import DemoWorkspace, open_workspace
from openaudiocopy.devices.hardware.detection.model import (
    CacheChoice,
    CacheDetection,
    Choice,
    DriveDetection,
    DriveOptions,
    DriveRecord,
    unknown,
)
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow


def inconclusive_record(workspace: DemoWorkspace) -> DriveRecord:
    return DriveRecord(
        detection=DriveDetection(
            identity=workspace.drive.identity,
            completed_at="2026-10-28T00:00:00+00:00",
            media_fingerprint=workspace.drive.layout.toc_hash,
            cache=CacheDetection(unknown()),
            accurate_stream=unknown(),
            c2_support=unknown(),
            c2_reliable=unknown(),
            c2_cache=CacheDetection(unknown()),
        ),
    )


@pytest.mark.parametrize(
    ("album", "scenario", "operation", "saved_unknown"),
    [
        ("horizons", Scenario.CLEAN, ExtractionOperation.TEST, True),
        ("quick", Scenario.CLEAN, ExtractionOperation.TEST_COPY, True),
        ("quick", Scenario.CLEAN, ExtractionOperation.TEST, False),
        ("quick", Scenario.RECOVERABLE, ExtractionOperation.TEST, False),
        ("quick", Scenario.CACHED, ExtractionOperation.TEST, True),
    ],
)
def test_known_virtual_read_features_reach_secure_extraction(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    album: str,
    scenario: Scenario,
    operation: ExtractionOperation,
    saved_unknown: bool,
) -> None:
    monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")

    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("The virtual workspace attempted a live request")

    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    settings = Preferences(tmp_path / "current.cfg")
    settings.update(
        {
            "drive/extraction/mode": "secure",
            "extraction/recovery_quality": "high",
        }
    )
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    controller.load_virtual(album, scenario)
    workspace = controller.virtual_workspace
    assert workspace is not None
    assert workspace.capabilities.load(workspace.drive.identity) is None
    saved = None
    if saved_unknown:
        saved = inconclusive_record(workspace)
        workspace.capabilities.save(saved)
        controller.load_virtual(album, scenario)
        workspace = controller.virtual_workspace
        assert workspace is not None

    if album == "horizons":
        # Reproduce the reported 3:52 track, including its silent final sectors.
        window.model.check_all(False)
        window.model.check_rows([0], True)
    else:
        window.model.check_all(True)

    destination = tmp_path / "output"
    destination.mkdir()
    dialog = controller.start_extraction(destination, operation=operation)
    assert dialog.plan.settings.read_mode == ReadMode.SECURE
    dialog.start()
    try:
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=30000)
    finally:
        controller.engine.cancel()
        qtbot.waitUntil(lambda: not controller.engine.busy)

    result = dialog.job_result
    assert result is not None
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert not dialog.plan.settings.secure.align_reads
    assert dialog.plan.settings.secure.bypass_cache == (scenario == Scenario.CACHED)
    for track in result.tracks:
        for read in track.passes:
            assert read.status == PassStatus.COMPLETE
            assert read.accuraterip.status == VerificationStatus.VERIFIED
            assert read.recovery.read_errors == 0
            assert read.recovery.alignment_rejections == 0
            assert read.recovery.nonfresh_reads == 0
            if scenario in (Scenario.CLEAN, Scenario.CACHED):
                assert read.recovery.status == RecoveryStatus.C2_CLEAN

    if scenario == Scenario.RECOVERABLE:
        assert result.tracks[0].recovery.status == RecoveryStatus.RECOVERED
    assert workspace.capabilities.load(workspace.drive.identity) == saved
    controller.settings.update({"general/show_status": False})
    dialog.accept()


def test_saved_virtual_settings_override_known_backend_defaults(tmp_path: Path) -> None:
    album = album_by_key("quick")
    workspace = open_workspace(tmp_path, album, Scenario.CLEAN)
    assert workspace.drive.secure_settings is not None
    assert not workspace.drive.secure_settings.align_reads
    record = DriveRecord(
        detection=inconclusive_record(workspace).detection,
        options=DriveOptions(
            cache=CacheChoice.UNCACHED,
            accurate_stream=Choice.OFF,
            c2=Choice.OFF,
        ),
    )
    workspace.capabilities.save(record)

    restored = open_workspace(tmp_path, album, Scenario.CLEAN)

    assert restored.drive.secure_settings is not None
    assert restored.drive.secure_settings.align_reads
    assert not restored.drive.secure_settings.use_c2
    assert restored.capabilities.load(restored.drive.identity) == record
