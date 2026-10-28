"""Capture real gap discovery against the isolated virtual disc."""

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from openaudiocopy.core.layout.discovery import DiscoveryProgress
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.theme import apply_theme
from openaudiocopy.ui.workflows.layout_discovery import LayoutDiscoveryDialog


def main() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication([])
    apply_theme(app, theme="native", color_scheme="dark")
    output = Path(__file__).resolve().parents[1] / "docs/screenshots/gap-progress.png"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="oac-gap-flow-") as work:
        root = Path(work)
        preferences = Preferences(root / "current.cfg")
        preferences.update({"general/appearance": "dark"})
        window = MainWindow(settings=preferences, library_path=root / "library.sqlite3")
        window.controller.load_virtual("horizons")
        window.show()
        window.controller.execute("detect_gaps")
        dialog = window.active_dialog
        assert isinstance(dialog, LayoutDiscoveryDialog)
        captured = False

        def capture(update: object) -> None:
            nonlocal captured
            if (
                not captured
                and isinstance(update, DiscoveryProgress)
                and update.stage == "Pregap"
                and update.track_number >= 3
            ):
                captured = dialog.grab().save(str(output))

        loop = QEventLoop()
        dialog.phase.connect(capture)
        dialog.finished.connect(loop.quit)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(dialog.reject)
        timeout.start(10000)
        loop.exec()
        timeout.stop()
        if not captured:
            raise RuntimeError("No gap progress was captured")
        window.close()
        app.processEvents()
    print(output)


if __name__ == "__main__":
    main()
