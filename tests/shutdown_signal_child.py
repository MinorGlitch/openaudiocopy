"""Exercise real process signals through the desktop entry point in isolation."""

import signal
import sys
import time
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent

from openaudiocopy import app
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.demo.backend import DemoConnection
from openaudiocopy.devices.hardware.interfaces import AudioTransfer
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow


def run(root: Path, scenario: str) -> None:
    windows: list[MainWindow] = []
    results = []

    def blocked_read(
        self: DemoConnection,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        (root / "ready").touch()
        try:
            cancel.wait(10)
            cancel.check()
            raise AssertionError("Extraction was not cancelled")
        finally:
            (root / "cleaning").touch()
            deadline = time.monotonic() + 10
            while not (root / "release").exists():
                if time.monotonic() > deadline:
                    raise AssertionError("Cleanup was not released")
                time.sleep(0.01)
            (root / "cleaned").touch()

    class Window(MainWindow):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(
                settings=Preferences(root / "current.cfg"),
                library_path=root / "library.sqlite3",
            )
            self.refused = False
            windows.append(self)
            QTimer.singleShot(0, self.start_test)

        def start_test(self) -> None:
            self.controller.media.timer.stop()
            if scenario != "extraction":
                (root / "ready").touch()
                return

            self.controller.settings.update(
                {
                    "drive/extraction/mode": "burst",
                    "general/show_status": False,
                    "verification/online": False,
                    "verification/ctdb": False,
                }
            )
            self.controller.engine.completed.connect(results.append)
            self.controller.start_extraction(root)

        def closeEvent(self, event: QCloseEvent) -> None:
            if scenario == "veto" and not self.refused:
                self.refused = True
                event.ignore()
                (root / "refused").touch()
                return
            super().closeEvent(event)

    app.MainWindow = Window
    app.default_preferences = lambda: Preferences(root / "current.cfg")
    DemoConnection.read_audio = blocked_read
    previous = {
        number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)
    }
    sys.argv = ["openaudiocopy", "--virtual-disc", "--virtual-album", "quick"]
    assert app.main() == 0

    controller = windows[0].controller
    assert not controller.engine.busy
    assert not controller.media.busy
    assert not controller.playback.service._thread.isRunning()
    assert controller.workspaces.closed
    assert all(
        signal.getsignal(number) == handler for number, handler in previous.items()
    )
    if scenario == "extraction":
        assert results and results[0].phase == JobPhase.CANCELLED
        assert (root / "cleaned").exists()
    (root / "finished").touch()


if __name__ == "__main__":
    run(Path(sys.argv[1]), sys.argv[2])
