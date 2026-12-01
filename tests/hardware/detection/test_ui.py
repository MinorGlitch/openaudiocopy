from dataclasses import replace
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QLabel
from pytestqt.qtbot import QtBot
from support.detection import record_for
from support.scripted_drive import CachedBackend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.model import (
    CacheDetection,
    DriveDetection,
    DriveOptions,
    Finding,
    Outcome,
    SelectableSpeeds,
    unknown,
)
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.ui.task_runner import TaskResult
from openaudiocopy.ui.workflows.drive_features import DriveFeaturesDialog
from openaudiocopy.ui.workflows.hardware import HardwareDialog


@pytest.mark.parametrize("rate", [None, 2112])
def test_loader_passes_selected_speed_to_detection(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rate: int | None
) -> None:
    backend = CachedBackend()
    calls: list[int | None] = []

    def detect(
        *_args: object, restore_speed: int | None, **_kwargs: object
    ) -> DriveDetection:
        calls.append(restore_speed)
        return record_for(backend).detection

    monkeypatch.setattr("openaudiocopy.ui.workflows.drive_features.detect", detect)
    dialog = HardwareDialog(
        HardwareService(backend),
        store=CapabilityStore(tmp_path),
        restore_speed=rate,
    )
    qtbot.addWidget(dialog)
    qtbot.waitUntil(dialog.features_button.isEnabled)
    dialog.features_selected()
    qtbot.waitUntil(lambda: dialog.features_dialog is not None)
    features = dialog.features_dialog
    assert features is not None

    features.start_detection()
    qtbot.waitUntil(lambda: not features.busy and features.record is not None)
    assert calls == [rate]
    features.reject()
    dialog.reject()


def test_invalid_saved_detection_keeps_cd_available_for_setup(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = CachedBackend()
    assert backend.identity is not None
    store = CapabilityStore(tmp_path)
    store.path(backend.identity).write_bytes(b"invalid detection")
    dialog = HardwareDialog(HardwareService(backend), store=store)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(dialog.load_button.isEnabled)

    dialog.load_selected()
    qtbot.waitUntil(lambda: dialog.selected_drive is not None)
    drive = dialog.selected_drive
    assert drive is not None
    assert not drive.info.supports_fresh_reads

    setup = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(setup)
    assert setup.record is None
    assert setup.detect_button.isEnabled()
    setup.reject()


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
    details.cache.setChecked(False)
    assert "Your choice" in details.assumptions.text()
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
    assert details.stream.isChecked() and details.cache.isChecked()
    details.cache.setChecked(False)
    details.accept()
    assert store.load(drive.identity) == measured
    dialog.save()
    expected = replace(measured, options=DriveOptions(caches_audio=False))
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
    details.cache.setChecked(False)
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
    assert "C2 Error Info: yes" in details.results.toPlainText()
    assert "reliability" not in details.results.toPlainText()
    assert "guaranteed by the source adapter" in details.assumptions.text()
    details.accept()
    dialog.save()
    assert workspace.capabilities.load(workspace.drive.identity) == measured
    assert dialog.configured_drive is not None
    assert dialog.configured_drive.secure_settings is not None
    assert not dialog.configured_drive.secure_settings.align_reads


def test_details_offer_c2_as_a_choice_and_explain_the_eviction_floor(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    store = CapabilityStore(tmp_path)
    # The drive returns C2 pointers and the measured cache bound is 16 sectors.
    store.save(record_for(backend))
    dialog = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(dialog)
    information = "\n".join(label.text() for label in dialog.findChildren(QLabel))
    assert "Audio is read twice unless you choose to use them" in information

    details = dialog.show_details()
    assert details is not None
    assert "Measured cache handling: 16 displacement" in details.results.toPlainText()
    assert "raised to the 512-sector minimum" in details.assumptions.text()
    assert details.c2.isEnabled() and not details.c2.isChecked()
    assert not details.options().use_c2

    details.c2.setChecked(True)
    assert details.options().use_c2
    details.accept()
    dialog.save()

    saved = store.load(drive.identity)
    assert saved is not None and saved.options.use_c2
    assert dialog.configured_drive is not None
    assert dialog.configured_drive.secure_settings is not None
    assert dialog.configured_drive.secure_settings.use_c2


def test_c2_cannot_be_chosen_on_a_drive_that_does_not_return_it(
    qtbot: QtBot, tmp_path: Path
) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    store = CapabilityStore(tmp_path)
    measured = record_for(backend)
    rejected = Finding(Outcome.NO, "The read path rejected C2 commands")
    store.save(
        replace(
            measured,
            detection=replace(measured.detection, c2_support=rejected),
            options=DriveOptions(use_c2=True),
        )
    )
    dialog = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(dialog)

    details = dialog.show_details()

    assert details is not None
    assert not details.c2.isEnabled() and not details.c2.isChecked()
    details.reject()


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


@pytest.mark.parametrize(
    ("speeds", "expected"),
    [
        (
            SelectableSpeeds(rates=(1765, 2823, 3529, 4234)),
            "Read speeds: 10× (1765 kB/s), 16× (2823 kB/s), 20× (3529 kB/s), "
            "24× (4234 kB/s). Slower requests are answered with 10×.",
        ),
        (
            SelectableSpeeds(
                rates=(176,), detail="Read-speed probing reached its limit"
            ),
            "Read speeds: 1× (176 kB/s). Slower requests are answered with 1×. "
            "The list may be incomplete: Read-speed probing reached its limit.",
        ),
        (
            None,
            "Read speeds: not determined. "
            "The drive's speed could not be set or read back.",
        ),
    ],
)
def test_details_list_the_speeds_the_drive_reported(
    qtbot: QtBot, tmp_path: Path, speeds: SelectableSpeeds | None, expected: str
) -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    store = CapabilityStore(tmp_path)
    measured = record_for(backend)
    store.save(
        replace(
            measured, detection=replace(measured.detection, selectable_speeds=speeds)
        )
    )
    dialog = DriveFeaturesDialog(drive, store)
    qtbot.addWidget(dialog)

    details = dialog.show_details()

    assert details is not None
    assert details.results.toPlainText().endswith(expected)
    details.reject()


def test_loader_close_waits_for_child_detection(qtbot: QtBot, tmp_path: Path) -> None:
    backend = CachedBackend()
    service = HardwareService(backend)
    store = CapabilityStore(tmp_path)
    parent = HardwareDialog(service, store=store)
    qtbot.addWidget(parent)
    qtbot.waitUntil(lambda: not parent.busy and parent.load_button.isEnabled())
    parent.features_button.click()
    qtbot.waitUntil(lambda: parent.features_dialog is not None)
    child = parent.features_dialog
    assert child is not None

    parent_results: list[int] = []
    parent.finished.connect(parent_results.append)
    started, finish = Event(), Event()

    def blocked(token: CancellationToken) -> object:
        started.set()
        finish.wait(3)
        token.check()
        return record_for(backend).detection

    child.runner.start(blocked)
    thread = child.runner._thread
    assert thread is not None and started.wait(1)
    event = QCloseEvent()
    try:
        parent.closeEvent(event)
        assert not event.isAccepted()
        assert thread.token.cancelled
        assert not parent_results
    finally:
        finish.set()
        assert thread.wait(1000)
        QApplication.processEvents()
        if child.isVisible():
            child.reject()

    qtbot.waitUntil(lambda: not parent.busy)
    assert parent_results == [0]
