"""Drive Check's packaged entry: its window, or the packaging smoke test."""

import json
import os
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

# Read-only tests that need no hardware: the virtual drive answers them.
SMOKE_TESTS = ("load-disc", "read-sectors", "read-method-mmc-2", "cd-text")


def smoke(report: Path) -> int:
    """Open the window on the virtual drive, run a few tests and report."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["OPENAUDIOCOPY_VIRTUAL_FAST"] = "1"
    try:
        failures = run_smoke_tests()
    except Exception:
        failures = [traceback.format_exc()]

    result = {"ok": True} if not failures else {"ok": False, "error": failures}
    report.write_text(json.dumps(result), encoding="utf-8")
    return 0 if not failures else 1


def run_smoke_tests() -> list[str]:
    from openaudiocopy_drive_check.model import Status
    from openaudiocopy_drive_check.window import DriveCheckWindow
    from PySide6.QtCore import QElapsedTimer
    from PySide6.QtWidgets import QApplication

    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.devices.hardware.interfaces import (
        DeviceListing,
        HardwareConnection,
    )
    from openaudiocopy.devices.hardware.service import HardwareService

    class NoDrives:
        """A machine with no drives: the smoke test never touches hardware."""

        def discover(self, cancel: CancellationToken) -> tuple[DeviceListing, ...]:
            return ()

        def connect(
            self, identifier: str, cancel: CancellationToken
        ) -> HardwareConnection:
            raise RuntimeError("The smoke test opens no real drive")

    app = QApplication(sys.argv[:1])
    window = DriveCheckWindow(
        hardware=HardwareService(NoDrives()),
        start_virtual=True,
    )
    window.show()

    def wait(ready: Callable[[], bool], milliseconds: int = 120_000) -> None:
        timer = QElapsedTimer()
        timer.start()
        while not ready() and timer.elapsed() < milliseconds:
            app.processEvents()

    wait(lambda: window.context is not None and not window.busy)
    window.run_tests([test for test in window.tests if test.key in SMOKE_TESTS])
    wait(lambda: not window.busy and not window.queue)
    failures = [
        f"{key}: {window.status(key).value} {window.records[key].outcome.detail}"
        for key in SMOKE_TESTS
        if window.status(key) != Status.PASSED
    ]
    window.close()
    return failures


def main() -> int:
    if sys.argv[1:2] == ["--vendor-helper"]:
        from frozen_vendor_helper import main as helper_main

        return helper_main(sys.argv[2:])

    if sys.argv[1:2] == ["--packaging-smoke-test"]:
        return smoke(Path(sys.argv[2]))

    from openaudiocopy_drive_check.app import main as application_main

    return application_main()


if __name__ == "__main__":
    raise SystemExit(main())
