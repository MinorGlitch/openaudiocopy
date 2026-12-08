"""Load a virtual disc in a main window and wait until it is in the drive."""

import time

from PySide6.QtTest import QTest

from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.ui.controller import WindowController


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
