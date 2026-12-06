import json
import threading
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog
from pytest import MonkeyPatch
from pytestqt.qtbot import QtBot
from support.writing import identity, shifted_drive

from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.writing.devices import Recorder, RecorderCorrections
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.writing.offsets import WriterOffsetStore
from openaudiocopy.ui.writing.calibration import CalibrationWindow


def device_identity(device: str) -> HardwareIdentity:
    """Identify the virtual recorder as the fixture writer, others by name."""
    return identity() if device == "virtual:recorder" else identity(device)


def window_for(
    qtbot: QtBot,
    tmp_path: Path,
    *,
    known_correction: int | None = 6,
) -> tuple[CalibrationWindow, VirtualWriter, list[int]]:
    backend = VirtualWriter(tmp_path / "recorder", write_shift=113, read_correction=6)
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    threads = []

    def get_identity(device: str, token: CancellationToken) -> HardwareIdentity:
        token.check()
        threads.append(threading.get_ident())
        return device_identity(device)

    window = CalibrationWindow(
        service,
        get_identity,
        WriterOffsetStore(tmp_path / "offsets"),
        backend.discover,
        backend.load,
        lambda _: known_correction,
    )
    qtbot.addWidget(window)
    window.show()
    window.discover()
    qtbot.waitUntil(lambda: not window.busy and window.media is not None)
    return window, backend, threads


def burn(qtbot: QtBot, window: CalibrationWindow) -> None:
    assert window.write_test.isEnabled()
    window.write_test.click()
    assert window.burn_confirmation.isVisible()
    window.confirm_write.click()
    assert window.job_progress.running
    assert window.job_progress.windowTitle() == "CD Write"
    assert window.job_progress.compact
    assert not window.job_progress.track.isVisible()
    qtbot.waitUntil(lambda: not window.busy, timeout=15000)
    assert window.burned is not None, window.status.text()
    assert not window.job_progress.isVisible()
    assert not window.job_progress.result_prompt.isVisible()


def measure(qtbot: QtBot, window: CalibrationWindow) -> None:
    assert window.measure.isEnabled()
    window.measure.click()
    assert window.measurement_progress.running
    assert window.measurement_progress.windowTitle() == "Measure Test Disc"
    assert not window.job_progress.isVisible()
    qtbot.waitUntil(lambda: not window.busy, timeout=15000)
    assert window.measurement is not None, window.status.text()
    assert not window.measurement_progress.running
    assert window.measurement_progress.sections.text() == "1 of 1"
    assert window.measurement_progress.close_button.text() == "OK"


def test_calibration_burn_measure_save_uses_workers_and_zero_offset(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _, threads = window_for(qtbot, tmp_path)
    assert not window.isModal()
    assert window.burn_options.isHidden()
    assert not window.measure.isEnabled()
    assert not window.save_offset.isEnabled()
    assert not window.refresh.autoDefault()
    assert window.write_test.isDefault()
    window.write_test.click()
    assert window.burn_confirmation.isVisible()
    window.burn_confirmation.reject()
    assert window.burned is None and not window.busy
    # A saved write offset is not used: the test CD is burned with none.
    window.write_options.offsets = RecorderCorrections(write=800)
    window.verify.setChecked(True)

    burn(qtbot, window)
    assert not window.write_test.isEnabled()
    assert window.burned is not None
    assert window.burned.result.report is not None
    report = json.loads(window.burned.result.report.read_text())
    assert report["options"]["write_offset"] == 0
    assert report["options"]["verify"] is False

    measure(qtbot, window)
    assert window.reader_correction.text() == "+6 samples"
    assert window.combined.text() == "+119 samples"
    assert window.writer_correction.text() == "+113 samples"
    assert window.measurement_progress.offset.text() == "+119 samples"
    assert window.measurement_progress.disc.text() == "Offset test disc"
    assert window.status.text() == ""
    assert not window.measurement_progress.status.isVisible()
    qtbot.keyClick(window.measurement_progress, Qt.Key.Key_Return)
    assert not window.measurement_progress.isVisible()
    assert window.save_offset.isEnabled()
    window.save_offset.click()
    qtbot.waitUntil(lambda: not window.busy)
    saved = window.offsets.load(identity())
    assert saved is not None and saved.frames == 113
    assert saved.test_id == window.burned.test.test_id
    assert threads and all(thread != threading.get_ident() for thread in threads)
    assert window.status.text().startswith("Saved +113 samples")
    window.reject()


def test_unknown_reader_correction_reports_combined_shift_without_save(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _, _ = window_for(qtbot, tmp_path, known_correction=None)
    burn(qtbot, window)
    measure(qtbot, window)
    assert window.reader_correction.text() == "Unknown"
    assert window.combined.text() == "+119 samples"
    assert window.writer_correction.text() == "—"
    assert not window.save_offset.isEnabled()
    assert window.offsets.load(identity()) is None
    window.reject()


def test_restart_receipt_can_be_measured_by_a_read_only_drive(
    qtbot: QtBot, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    first, backend, _ = window_for(qtbot, tmp_path)
    burn(qtbot, first)
    burned = first.burned
    assert burned is not None
    first.reject()

    reader = Recorder("virtual:reader", "Read-only drive")
    window = CalibrationWindow(
        first.service,
        lambda device, _: device_identity(device),
        first.offsets,
        lambda _: (reader,),
        lambda *_: shifted_drive(burned, 91),
        lambda _: -22,
    )
    qtbot.addWidget(window)
    window.show()
    window.discover()
    qtbot.waitUntil(lambda: not window.busy and window.media is not None)
    assert window.reader.currentData() == reader
    assert window.recorder.currentData() == backend.recorder
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileName",
        lambda *args: (str(burned.test.receipt), ""),
    )
    window.open_test.click()
    qtbot.waitUntil(lambda: not window.busy)
    measure(qtbot, window)
    assert window.writer_correction.text() == "+113 samples"

    window.save_offset.click()
    qtbot.waitUntil(lambda: not window.busy)
    saved = window.offsets.load(identity())
    assert saved is not None and saved.reader_identity == identity(reader.identifier)
    assert window.offsets.load(identity(reader.identifier)) is None
    window.reader.addItem("Other reader", Recorder("other", "Other reader"))
    window.reader.setCurrentIndex(1)
    assert window.measurement is None
    assert not window.save_offset.isEnabled()
    window.reject()


def test_invalid_receipt_clears_previous_measurement(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _, _ = window_for(qtbot, tmp_path)
    burn(qtbot, window)
    measure(qtbot, window)
    window.load_test(tmp_path / "missing.json")
    qtbot.waitUntil(lambda: not window.busy)
    assert window.burned is None
    assert window.measurement is None
    assert not window.measure.isEnabled()
    assert not window.save_offset.isEnabled()
    assert window.offsets.load(identity()) is None
    window.reject()


def test_closing_measurement_cancels_and_waits_for_reader_cleanup(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _, _ = window_for(qtbot, tmp_path)
    burn(qtbot, window)
    entered, cleaned = threading.Event(), threading.Event()

    def loading(_: str, token: CancellationToken) -> AudioDrive:
        entered.set()
        try:
            while not token.cancelled:
                cleaned.wait(0.01)
            token.check()
            raise AssertionError("Cancellation should stop reading")
        finally:
            cleaned.set()

    window.load_reader = loading
    window.measure.click()
    qtbot.waitUntil(entered.is_set)
    assert not window.write_test.isEnabled()
    assert not window.measure.isEnabled()
    assert not window.save_offset.isEnabled()
    assert not window.reader.isEnabled()
    assert window.measurement_progress.running
    window.reject()
    qtbot.waitUntil(lambda: not window.busy and not window.isVisible())
    assert cleaned.is_set()
    assert window.measurement is None


def test_failed_measurement_clears_previous_result_in_analysis_window(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, backend, _ = window_for(qtbot, tmp_path)
    burn(qtbot, window)
    measure(qtbot, window)
    window.measurement_progress.reject()
    backend.path.unlink()

    window.measure.click()
    qtbot.waitUntil(lambda: not window.busy)
    analysis = window.measurement_progress
    assert window.measurement is None
    assert analysis.isVisible() and not analysis.running
    assert analysis.offset.text() == "—"
    assert analysis.disc.text() == "Not confirmed"
    assert analysis.status.text()
    assert analysis.status.height() >= analysis.status.heightForWidth(
        analysis.status.width()
    )
    assert analysis.close_button.isVisible() and not analysis.cancel.isVisible()
    assert not window.save_offset.isEnabled()
    window.reject()


def test_analysis_cancel_waits_for_the_reader_without_closing_calibration(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _, _ = window_for(qtbot, tmp_path)
    burn(qtbot, window)
    entered, cleaned = threading.Event(), threading.Event()

    def loading(_: str, token: CancellationToken) -> AudioDrive:
        entered.set()
        try:
            while not token.cancelled:
                cleaned.wait(0.01)
            token.check()
            raise AssertionError("Cancellation should stop reading")
        finally:
            cleaned.set()

    window.load_reader = loading
    window.measure.click()
    qtbot.waitUntil(entered.is_set)
    analysis = window.measurement_progress
    assert analysis.sections.text() == "0 of 1"
    analysis.close()
    assert analysis.isVisible()
    qtbot.waitUntil(lambda: not window.busy)
    assert cleaned.is_set()
    assert window.isVisible() and window.measurement is None
    assert analysis.status.text() == "Cancelled"
    assert not analysis.running
    analysis.close_button.click()
    assert not analysis.isVisible()
    window.reject()


def test_failed_test_burn_requires_fresh_media_inspection(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, backend, _ = window_for(qtbot, tmp_path)
    backend.insert(CONDITIONS[2], CancellationToken())
    window.inspect()
    qtbot.waitUntil(lambda: not window.busy)

    window.write_test.click()
    window.confirm_write.click()
    qtbot.waitUntil(lambda: not window.busy)
    assert window.burned is None
    assert window.media is None
    assert not window.write_test.isEnabled()
    assert "Refresh" in window.media_label.text()
    assert "failed" in window.status.text()
    assert not window.job_progress.isVisible()
    assert not window.job_progress.result_prompt.isVisible()
    window.reject()
