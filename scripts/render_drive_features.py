"""Render the compact detector after actual reads of the clean virtual disc."""

import os
import tempfile
import time
from pathlib import Path

from PySide6.QtWidgets import QApplication

from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.ui.theme import apply_theme
from openaudiocopy.ui.workflows.drive_features import DriveFeaturesDialog


def main() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication([])
    output = Path(__file__).resolve().parents[1] / "docs/screenshots"
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="oac-drive-features-") as directory:
        workspace = open_workspace(
            Path(directory), album_by_key("quick"), Scenario.CLEAN
        )
        dialog = DriveFeaturesDialog(workspace.drive, workspace.capabilities)
        dialog.show()
        dialog.start_detection()
        deadline = time.monotonic() + 30
        try:
            while dialog.record is None or dialog.busy:
                app.processEvents()
                if time.monotonic() >= deadline:
                    raise RuntimeError("Virtual drive detection did not finish")
                time.sleep(0.005)
            for scheme in ("light", "dark"):
                apply_theme(app, theme="native", color_scheme=scheme)
                app.processEvents()
                path = output / f"drive-features-{scheme}.png"
                if not dialog.grab().save(str(path)):
                    raise RuntimeError("Could not save the detection preview")
                print(path)
        finally:
            dialog.reject()
            while dialog.busy:
                app.processEvents()
                time.sleep(0.005)
            app.processEvents()


if __name__ == "__main__":
    main()
