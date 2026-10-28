"""Capture the actual F3 workflow with an offline virtual hidden-audio disc."""

import tempfile
import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.theme import apply_theme
from openaudiocopy.ui.workflows.gap_silence import GapSilenceDialog


def main() -> None:
    app = QApplication([])
    apply_theme(app, theme="native", color_scheme="dark")
    output = Path(__file__).resolve().parents[1] / "docs/screenshots/gap-silence.png"
    with tempfile.TemporaryDirectory(prefix="oac-gap-silence-") as directory:
        root = Path(directory)
        preferences = Preferences(root / "current.cfg")
        preferences.update({"general/appearance": "dark"})
        window = MainWindow(settings=preferences)
        window.controller.load_virtual("quick", Scenario.GAP_AUDIO)
        window.show()
        window.controller.execute("test_gaps")
        deadline = time.monotonic() + 15
        try:
            while time.monotonic() < deadline:
                app.processEvents()
                dialog = window.active_dialog
                if isinstance(dialog, GapSilenceDialog) and dialog.analysis is not None:
                    app.processEvents()
                    assert dialog.grab().save(str(output))
                    print(output)
                    return
                time.sleep(0.005)
            raise RuntimeError("Gap analysis did not complete")
        finally:
            window.close()
            while window.isVisible():
                app.processEvents()
                time.sleep(0.005)


if __name__ == "__main__":
    main()
