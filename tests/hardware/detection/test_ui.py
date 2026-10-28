from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import (
    CacheChoice,
    CacheDetection,
    DriveOptions,
    unknown,
)
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.ui.task_runner import TaskResult
from openaudiocopy.ui.workflows.drive_features import DriveFeaturesDialog
from openaudiocopy.ui.workflows.hardware import HardwareDialog

from ..cache_fakes import CachedBackend
from .test_store_strategy import record_for


def test_detection_is_staged_until_save_then_used_on_next_load(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = CachedBackend()
    service = HardwareService(backend)
    store = CapabilityStore(tmp_path / "drives")
    drive = service.load(backend.info.identifier, CancellationToken())
    record = record_for(backend)
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.drive_features.detect",
        lambda *_args, **_kwargs: record.detection,
    )
    dialog = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.detect_button.click()
    qtbot.waitUntil(lambda: dialog.record is not None and not dialog.busy)
    assert not store.directory.exists()
    assert dialog.apply_button.isEnabled()
    dialog.apply_button.click()
    assert store.load(drive.identity) == record
    assert dialog.configured_drive is not None
    assert dialog.configured_drive.info.supports_fresh_reads

    loader = HardwareDialog(service, store=store)
    qtbot.addWidget(loader)
    qtbot.waitUntil(loader.load_button.isEnabled)
    loader.load_button.click()
    qtbot.waitUntil(lambda: loader.selected_drive is not None)
    assert loader.selected_drive is not None
    assert loader.selected_drive.info.requires_cache_bypass
    assert loader.selected_drive.secure_settings is not None
    assert not loader.selected_drive.secure_settings.align_reads


def test_cancelled_dialog_does_not_replace_saved_settings(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    store = CapabilityStore(tmp_path)
    original = record_for(backend)
    store.save(original)
    dialog = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(dialog)
    details = dialog.show_details()
    assert details is not None
    details.cache.setCurrentIndex(details.cache.findData("uncached"))
    assert "Assumption" in details.assumptions.text()
    details.accept()
    dialog.reject()
    assert store.load(drive.identity) == original


def test_manual_cache_choice_survives_restart_without_changing_detection(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    store = CapabilityStore(tmp_path)
    measured = record_for(backend)
    store.save(measured)
    dialog = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(dialog)
    details = dialog.show_details()
    assert details is not None
    details.cache.setCurrentIndex(details.cache.findData("uncached"))
    details.accept()
    assert store.load(drive.identity) == measured
    dialog.save()
    expected = replace(measured, options=DriveOptions(cache=CacheChoice.UNCACHED))
    assert CapabilityStore(tmp_path).load(drive.identity) == expected
    assert dialog.configured_drive is not None
    assert not dialog.configured_drive.info.requires_cache_bypass


def test_details_cancel_discards_choices_and_keeps_findings(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    store = CapabilityStore(tmp_path)
    measured = record_for(backend)
    store.save(measured)
    dialog = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(dialog)
    details = dialog.show_details()
    assert details is not None
    details.cache.setCurrentIndex(details.cache.findData("uncached"))
    details.reject()
    dialog.save()
    assert store.load(drive.identity) == measured


def test_summary_shows_measured_unknowns_not_adapter_guarantees(
    qtbot: QtBot, tmp_path: Path
) -> None:
    from openaudiocopy.demo.catalog import Scenario, album_by_key
    from openaudiocopy.demo.workspace import open_workspace

    workspace = open_workspace(tmp_path, album_by_key("quick"), Scenario.CLEAN)
    measured = record_for(CachedBackend())
    measured = replace(
        measured,
        detection=replace(
            measured.detection,
            identity=workspace.drive.identity,
            cache=CacheDetection(unknown("Timing did not distinguish the cache")),
            accurate_stream=unknown("No independent comparisons"),
            c2_cache=CacheDetection(unknown()),
        ),
    )
    workspace.capabilities.save(measured)
    dialog = DriveFeaturesDialog(workspace.drive, workspace.capabilities)
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.result_values["cache"].text() == "Inconclusive"
    assert dialog.result_values["stream"].text() == "Inconclusive"
    assert dialog.result_values["c2"].text() == "Yes"
    assert not dialog.busy
    details = dialog.show_details()
    assert details is not None
    assert "C2 reliability: inconclusive" in details.results.toPlainText()
    assert "guaranteed by the source adapter" in details.assumptions.text()
    details.accept()
    dialog.save()
    assert workspace.capabilities.load(workspace.drive.identity) == measured
    assert dialog.configured_drive is not None
    assert dialog.configured_drive.secure_settings is not None
    assert not dialog.configured_drive.secure_settings.align_reads


def test_failed_retest_identifies_retained_results(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    store = CapabilityStore(tmp_path)
    original = record_for(backend)
    store.save(original)
    dialog = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(dialog)
    dialog.task_finished(TaskResult(error="Disc was removed"))
    assert dialog.status.text() == "Disc was removed"
    assert "Previous detection results" in dialog.wait_notice.text()
    assert dialog.result_values["stream"].text() == "Yes"
    assert store.load(drive.identity) == original


def test_cancel_running_detection_never_applies_partial_results(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(_drive: object, cancel: CancellationToken, **_kwargs: object) -> None:
        cancel.wait(10)

    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    store = CapabilityStore(tmp_path / "drives")
    monkeypatch.setattr("openaudiocopy.ui.workflows.drive_features.detect", run)
    dialog = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.detect_button.click()
    qtbot.waitUntil(lambda: dialog.busy)
    assert not dialog.apply_button.isEnabled()
    assert not dialog.details_button.isEnabled()
    dialog.reject()
    qtbot.waitUntil(lambda: not dialog.busy and not dialog.isVisible())
    assert not store.directory.exists()
    assert dialog.configured_drive is None
