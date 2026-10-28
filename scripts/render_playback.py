"""Capture the real virtual-disc playback UI through a muted native audio sink."""

import tempfile
import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from openaudiocopy.core.playback.model import PlaybackState
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.theme import apply_theme


def main() -> None:
    app = QApplication([])
    apply_theme(app, theme="native", color_scheme="dark")
    output = Path(__file__).resolve().parents[1] / "docs/screenshots/playback.png"
    with tempfile.TemporaryDirectory(prefix="oac-playback-") as directory:
        root = Path(directory)
        preferences = Preferences(root / "current.cfg")
        preferences.update({"general/appearance": "dark", "playback/volume": 0})
        window = MainWindow(settings=preferences, library_path=root / "library.sqlite3")
        window.controller.load_virtual("quick")
        window.show()
        service = window.controller.playback.service
        window.controller.transport("play")
        deadline = time.monotonic() + 5
        try:
            while time.monotonic() < deadline and service.position < 44100:
                app.processEvents()
                if service.state == PlaybackState.FAILED:
                    raise RuntimeError(window.profiles.notice.text())
                time.sleep(0.005)
            if service.position < 44100:
                raise RuntimeError("Native playback did not advance")
            assert window.grab().save(str(output))
            print(output)
        finally:
            window.close()
            while window.isVisible():
                app.processEvents()
                time.sleep(0.005)


if __name__ == "__main__":
    main()
