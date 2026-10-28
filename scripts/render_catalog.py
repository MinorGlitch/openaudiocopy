"""Capture catalog settings and real offline extraction progress."""

import tempfile
import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.theme import apply_preferences


def main() -> None:
    app = QApplication([])
    output = Path(__file__).resolve().parents[1] / "docs/screenshots"
    with tempfile.TemporaryDirectory(prefix="oac-catalog-") as directory:
        root = Path(directory)
        settings = Preferences(root / "current.cfg")
        settings.update(
            {"general/appearance": "dark", "general/show_status": False},
        )
        apply_preferences(settings)
        preferences = SettingsDialog("eac", settings=settings)
        preferences.tabs.setCurrentIndex(list(preferences.pages).index("Catalog"))
        preferences.show()
        app.processEvents()
        assert preferences.grab().save(str(output / "catalog-settings.png"))
        preferences.reject()

        window = MainWindow(settings=settings, library_path=root / "library.sqlite3")
        window.controller.load_virtual("horizons")
        window.show()
        dialog = window.controller.start_extraction(
            root, output_mode=OutputMode.CATALOG
        )
        deadline = time.monotonic() + 30
        try:
            while time.monotonic() < deadline:
                app.processEvents()
                if dialog.track_progress.elapsed.text() not in ("", "—"):
                    app.processEvents()
                    assert dialog.grab().save(str(output / "catalog-progress.png"))
                    print(output / "catalog-progress.png")
                    return
                time.sleep(0.01)
            raise RuntimeError("Catalog progress did not begin")
        finally:
            window.close()
            while window.isVisible():
                app.processEvents()
                time.sleep(0.005)


if __name__ == "__main__":
    main()
