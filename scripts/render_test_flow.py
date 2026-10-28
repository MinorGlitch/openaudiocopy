"""Capture the real virtual-disc test flow without using personal data or services."""

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.theme import apply_theme
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


def main() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication([])
    apply_theme(app, theme="native", color_scheme="dark")
    output = Path(__file__).resolve().parents[1] / "docs/screenshots"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="oac-test-flow-") as work:
        root = Path(work)
        preferences = Preferences(root / "current.cfg")
        preferences.update({"general/appearance": "dark"})
        window = MainWindow(settings=preferences, library_path=root / "library.sqlite3")
        window.controller.load_virtual("horizons")
        window.show()
        window.controller.execute("test_tracks")
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog)
        captured = False

        def capture(event: JobProgress) -> None:
            nonlocal captured
            if (
                captured
                or event.phase != JobPhase.TESTING
                or event.track_done < 44100 * 20
            ):
                return
            captured = True
            dialog.grab().save(str(output / "test-progress.png"))
            window.controller.engine.cancel()

        loop = QEventLoop()
        window.controller.engine.progress.connect(capture)
        window.controller.engine.completed.connect(loop.quit)
        QTimer.singleShot(30000, window.controller.engine.cancel)
        loop.exec()
        if not captured:
            raise RuntimeError("No test progress was captured")
        dialog.accept()
        window.close()
        app.processEvents()
    print(output / "test-progress.png")


if __name__ == "__main__":
    main()
