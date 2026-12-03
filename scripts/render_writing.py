"""Check real virtual writing dialogs, including native macOS sheet geometry.

QT_QPA_PLATFORM=cocoa uv run python scripts/render_writing.py --output /tmp/oac-writing
The windows stay off screen; all audio, recorder state and reports are temporary.
"""

import argparse
import os
import tempfile
import time
import wave
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton, QWidget

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.writing.offsets import WriterOffsetStore
from openaudiocopy.ui.writing.calibration import CalibrationWindow
from openaudiocopy.ui.writing.dialogs import WriteProgressDialog
from openaudiocopy.ui.writing.measurement import OffsetMeasurementDialog
from openaudiocopy.ui.writing.window import WritingWindow


def wait(app: QApplication, condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        if time.monotonic() > deadline:
            raise RuntimeError("Virtual writing did not settle")
        app.processEvents()
        time.sleep(0.002)
    app.processEvents()


def hide_from_desktop(window: QWidget) -> None:
    for widget in (window, *window.findChildren(QDialog)):
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)


def capture(
    app: QApplication,
    widget: QWidget,
    output: Path,
    name: str,
    *,
    settle: bool = True,
) -> None:
    # Cocoa posts a second layout request when a sheet changes its button roles.
    # The component also reserves each button's native height during that change.
    if settle:
        app.processEvents()
        app.processEvents()
    assert widget.isVisible(), f"{name}: no production dialog was opened"
    for button in widget.findChildren(QPushButton):
        if not button.isVisible():
            continue
        geometry = (
            f"{name}: {button.text()} size={button.size().toTuple()}, "
            f"hint={button.sizeHint().toTuple()}, window={widget.size().toTuple()}, "
            f"bottom={button.mapTo(widget, button.rect().bottomRight()).toTuple()}"
        )
        assert button.height() >= button.sizeHint().height(), geometry
        assert button.width() >= button.sizeHint().width(), geometry
        assert widget.rect().contains(button.mapTo(widget, button.rect().topLeft())), (
            geometry
        )
        assert widget.rect().contains(
            button.mapTo(widget, button.rect().bottomRight())
        ), geometry
    if (
        isinstance(widget, (WriteProgressDialog, OffsetMeasurementDialog))
        and widget.status.isVisible()
        and widget.status.text()
    ):
        required = widget.status.heightForWidth(widget.status.width())
        assert widget.status.height() >= required, name
    if isinstance(widget, WriteProgressDialog):
        assert widget.progress.width() >= widget.width() * 0.6, name
        assert widget.height() <= 220, name
    assert widget.grab().save(str(output / f"{name}.png"))


def service(root: Path, *, failure: bool) -> tuple[WritingService, VirtualWriter]:
    backend = VirtualWriter(root / "recorder")
    if failure:
        backend.insert(CONDITIONS[2], CancellationToken())
    return (
        WritingService(backend, root / "jobs", backend.load, backend.reserve),
        backend,
    )


def layout_flow(app: QApplication, root: Path, output: Path, mode: str) -> None:
    root.mkdir()
    source = root / "track.wav"
    with wave.open(str(source), "wb") as stream:
        stream.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        stream.writeframes(b"\x01\x00\xff\xff" * (8 * 44100))
    writer, backend = service(root, failure=mode == "failure")
    if mode == "mismatch":
        backend.insert(CONDITIONS[1], CancellationToken())
    window = WritingWindow(writer)
    hide_from_desktop(window)
    window.show()
    window.discover()
    wait(app, lambda: not window.busy and window.media is not None)
    window.set_project(open_files((source,), CancellationToken()))
    window.write_mode.setCurrentIndex(1 if mode == "simulation" else 0)
    if mode == "success":
        capture(app, window, output, "layout")
    window.write_layout.click()
    if mode == "success":
        capture(app, window.write_options, output, "write-options")
    window.write.click()
    assert window.busy and window.write_progress.running
    if mode == "cancelled":
        window.write_progress.request_cancel()
        capture(app, window.write_progress, output, "write-cancelling", settle=False)
    else:
        capture(
            app, window.write_progress, output, f"write-{mode}-running", settle=False
        )
    wait(app, lambda: not window.busy)
    assert not window.write_progress.running
    assert not window.write_progress.isVisible()
    result = window.last_result
    assert result is not None
    if mode == "success":
        assert result.written and result.verification_status == "Matched"
    elif mode == "mismatch":
        assert result.written and result.verification_status == "Mismatched"
    elif mode == "simulation":
        assert result.simulated and not result.written
    else:
        assert not result.written
    prompt = window.write_progress.result_prompt
    expected_icon = (
        QMessageBox.Icon.Information
        if mode in ("success", "simulation")
        else QMessageBox.Icon.Warning
    )
    assert prompt.icon() == expected_icon
    capture(app, prompt, output, f"write-{mode}")
    if mode == "failure":
        assert "Report:" in prompt.detailedText()
        assert "Report:" not in prompt.text() + prompt.informativeText()
        details = next(
            button
            for button in prompt.findChildren(QPushButton)
            if "Details" in button.text()
        )
        details.click()
        capture(app, prompt, output, "write-failure-details")
    prompt.accept()
    window.close()


def calibration_flow(
    app: QApplication, root: Path, output: Path, *, failure: bool
) -> None:
    writer, backend = service(root, failure=failure)
    reader_failure = False

    def identity(device: str, token: CancellationToken) -> HardwareIdentity:
        token.check()
        return HardwareIdentity("Virtual writer", "1", "virtual", "render")

    def load_reader(device: str, token: CancellationToken) -> AudioDrive:
        if reader_failure:
            raise OSError(
                "The virtual reader could not read the offset test disc. "
                "Insert the test disc and try again."
            )
        return backend.load(device, token)

    window = CalibrationWindow(
        writer,
        identity,
        WriterOffsetStore(root / "offsets"),
        backend.discover,
        load_reader,
        lambda _: 0,
    )
    hide_from_desktop(window)
    window.show()
    window.discover()
    wait(app, lambda: not window.busy and window.media is not None)
    window.write_test.click()
    capture(app, window.burn_confirmation, output, "calibration-confirmation")
    window.confirm_write.click()
    assert window.busy and window.job_progress.running
    assert window.job_progress.compact
    assert window.job_progress.windowTitle() == "CD Write"
    capture(app, window.job_progress, output, "calibration-writing", settle=False)
    wait(app, lambda: not window.busy)
    mode = "failure" if failure else "success"
    assert not window.job_progress.running
    assert not window.job_progress.isVisible()
    assert not window.job_progress.result_prompt.isVisible()
    assert (window.burned is None) == failure
    capture(app, window, output, f"calibration-{mode}")
    if not failure:
        window.measure.click()
        assert window.busy and window.measurement_progress.running
        assert not window.job_progress.isVisible()
        capture(
            app, window.measurement_progress, output, "offset-analyzing", settle=False
        )
        wait(app, lambda: not window.busy)
        assert window.measurement is not None
        capture(app, window.measurement_progress, output, "offset-measured")
        window.measurement_progress.reject()
        reader_failure = True
        window.measure.click()
        wait(app, lambda: not window.busy)
        assert window.measurement is None
        capture(app, window.measurement_progress, output, "offset-read-failed")
        window.measurement_progress.reject()
        reader_failure = False
        window.measure.click()
        window.measurement_progress.request_cancel()
        capture(
            app, window.measurement_progress, output, "offset-cancelling", settle=False
        )
        wait(app, lambda: not window.busy)
        assert not window.measurement_progress.running
        capture(app, window.measurement_progress, output, "offset-cancelled")
        window.measurement_progress.reject()
    window.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/oac-writing"))
    args = parser.parse_args()
    output: Path = args.output
    output.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication([])
    with tempfile.TemporaryDirectory(prefix="oac-writing-render-") as work:
        root = Path(work)
        for mode in ("failure", "success", "cancelled", "mismatch", "simulation"):
            layout_flow(app, root / mode, output, mode)
        for failure in (True, False):
            calibration_flow(
                app, root / f"calibration-{failure}", output, failure=failure
            )
    print(f"Writing visual checks passed: {output}")


if __name__ == "__main__":
    main()
