"""Capture a real virtual-disc extraction using temporary output and preferences."""

import os
import tempfile
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.devices.virtual import FaultKind, ReadFault, demonstration_drive
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.theme import apply_theme
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication([])
    apply_theme(app)
    output = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
    output.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="openaudiocopy-core-render-") as temporary:
        root = Path(temporary)
        settings = Preferences(root / "current.cfg")
        settings.update({"drive/extraction/mode": "secure"})

        window = MainWindow(settings=settings)
        window.controller.load_drive(
            demonstration_drive(
                read_latency=0.02,
                faults=(ReadFault(1, FaultKind.CORRUPT, corrupt_frames=(100,)),),
            )
        )

        window.show()
        app.processEvents()
        window.grab().save(str(output / "core-main.png"))

        window.model.check_all(False)
        window.model.check_rows([0], True)

        dialog = window.controller.start_extraction(root)
        dialog.plan = replace(
            dialog.plan,
            accuraterip_file=Path(__file__).resolve().parents[1]
            / "tests/fixtures/accuraterip/virtual-disc.bin",
        )

        app.processEvents()
        dialog.grab().save(str(output / "core-ready.png"))

        captured = False

        def capture(event: JobProgress) -> None:
            nonlocal captured

            if (
                not captured
                and event.phase == JobPhase.READING
                and event.track_done > 0
            ):
                dialog.grab().save(str(output / "core-reading.png"))
                captured = True

        loop = QEventLoop()
        window.controller.engine.progress.connect(capture)
        window.controller.engine.completed.connect(loop.quit)

        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(window.controller.engine.cancel)
        timeout.start(10_000)

        dialog.start()
        loop.exec()
        timeout.stop()

        result = dialog.job_result
        if result is None or result.phase != JobPhase.COMPLETED:
            raise RuntimeError(f"Core screenshot extraction failed: {result}")

        dialog.grab().save(str(output / "core-completed.png"))
        report = EngineResultsDialog(result)
        report.show()
        app.processEvents()
        report.grab().save(str(output / "core-results.png"))
        report.close()
        window.close()

    print(f"Core screenshots saved to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
