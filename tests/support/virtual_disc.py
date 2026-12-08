"""Load a virtual disc in a main window and wait for the window to act on it."""

import time

from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot

from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.ui.controller import WindowController
from openaudiocopy.ui.main_window import MainWindow


def load_virtual(
    controller: WindowController,
    album: str = "horizons",
    scenario: Scenario = Scenario.CLEAN,
    timeout: float = 30.0,
) -> None:
    """Load a virtual disc and wait until the window can act on it.

    The window waits for its startup cleanup and other workspace work before it
    opens a virtual disc, and its commands wait while the workspace opens its
    catalogs. Both take longer on slow machines, so a test that acts straight
    after load_virtual can act on the previous disc or find commands ignored.
    """
    controller.load_virtual(album, scenario)

    def loaded() -> bool:
        workspace = controller.virtual_workspace
        return (
            controller._pending_virtual is None
            and workspace is not None
            and workspace.album.key == album
            and workspace.scenario == scenario
            # Commands wait while the workspace opens its catalogs.
            and not controller.workspaces.busy
        )

    deadline = time.monotonic() + timeout
    while not loaded():
        if time.monotonic() > deadline:
            raise AssertionError(f"The virtual disc {album} ({scenario}) did not load")
        QTest.qWait(10)


def opened[T](qtbot: QtBot, window: MainWindow, kind: type[T]) -> T:
    """Wait for a command's window to open and return it.

    A command waits for a drive poll in progress before it opens its window,
    and slow machines poll for longer.
    """
    qtbot.waitUntil(lambda: isinstance(window.active_dialog, kind), timeout=15000)
    dialog = window.active_dialog
    assert isinstance(dialog, kind)
    return dialog
