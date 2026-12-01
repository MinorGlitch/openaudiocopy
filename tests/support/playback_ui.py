"""A main window prepared for playback tests."""

from pathlib import Path

from pytestqt.qtbot import QtBot

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from support.playback import Output


def window_for(qtbot: QtBot, tmp_path: Path) -> tuple[MainWindow, list[Output]]:
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    outputs = []

    def factory() -> Output:
        output = Output()
        outputs.append(output)
        return output

    window.controller.playback.service._worker.factory = factory
    window.show()
    return window, outputs


def close(qtbot: QtBot, window: MainWindow) -> None:
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=10000)
    assert not window.controller.playback.service.busy
