"""Capture the real range selector after discovery on the offline virtual album."""

import tempfile
import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.copy_range import CopyRangeDialog


def main() -> None:
    app = QApplication([])
    output = Path(__file__).resolve().parents[1] / "docs/screenshots/copy-range.png"
    with tempfile.TemporaryDirectory(prefix="oac-range-") as directory:
        root = Path(directory)
        preferences = Preferences(root / "current.cfg")
        preferences.update({"general/appearance": "dark"})
        window = MainWindow(settings=preferences, library_path=root / "library.sqlite3")
        window.controller.load_virtual("horizons")
        window.show()
        window.controller.execute("range_wav")
        deadline = time.monotonic() + 15
        try:
            while time.monotonic() < deadline:
                app.processEvents()
                dialog = window.active_dialog
                if isinstance(dialog, CopyRangeDialog):
                    dialog.start_position.set_position(300)
                    dialog.end_position.set_position(300 + 3 * 60 * 75 - 1)
                    app.processEvents()
                    assert dialog.grab().save(str(output))
                    print(output)
                    return
                time.sleep(0.005)
            raise RuntimeError("Range selector did not open")
        finally:
            window.close()
            while window.isVisible():
                app.processEvents()
                time.sleep(0.005)


if __name__ == "__main__":
    main()
