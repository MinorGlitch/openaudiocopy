"""Render deterministic UI previews without touching the user's saved preferences."""

import argparse
import os
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import ConfigurationWizard, SettingsDialog
from openaudiocopy.ui.theme import apply_theme
from openaudiocopy.ui.workflows import (
    AccurateRipResultsDialog,
    AccurateRipSubmissionDialog,
    CDInformationDialog,
    CompressionQueueDialog,
    CopyRangeDialog,
    ExtractionDialog,
    ResultsDialog,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/screenshots"))
    parser.add_argument(
        "--appearance", choices=("system", "light", "dark"), default="system"
    )
    parser.add_argument("--theme", choices=("native", "stock"), default="native")
    parser.add_argument(
        "--hidden", action="store_true", help="Render without displaying windows"
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    app = QApplication([])
    apply_theme(
        app,
        theme=args.theme,
        color_scheme="auto" if args.appearance == "system" else args.appearance,
    )
    app.processEvents()

    def capture(widget: QWidget, name: str) -> None:
        if args.hidden:
            widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)

        widget.show()
        app.processEvents()

        if not widget.grab().save(str(args.output / f"{name}.png")):
            raise RuntimeError(f"Could not save {name}")

    with tempfile.TemporaryDirectory(prefix="openaudiocopy-render-") as directory:
        settings = Preferences(Path(directory) / "current.cfg")
        settings.update(
            {
                "general/theme": args.theme,
                "general/appearance": "auto"
                if args.appearance == "system"
                else args.appearance,
            }
        )

        window = MainWindow(settings=settings)
        capture(window, "main-empty")

        window.controller.load_demo()
        capture(window, "main-demo")

        window.resize(1050, 540)
        capture(window, "main-minimum")

        window.close()

        for category in ("eac", "drive", "compression", "metadata", "editor"):
            dialog = SettingsDialog(category, settings=settings)

            for index in range(dialog.tabs.count()):
                dialog.tabs.setCurrentIndex(index)
                capture(dialog, f"settings-{category}-{index:02}")

            dialog.close()

        wizard = ConfigurationWizard(service=window.controller.setup_service())
        capture(wizard, "wizard-welcome")
        wizard.close()
        extraction = ExtractionDialog(["First Light", "Open Water"])
        extraction.start()

        for _ in range(6):
            extraction.advance()

        extraction.timer.stop()
        capture(extraction, "extraction")

        for _ in range(34):
            extraction.advance()

        results = extraction.results
        extraction.close()
        previews = (
            (ResultsDialog(results), "results"),
            (AccurateRipResultsDialog(results), "accuraterip-results"),
            (AccurateRipSubmissionDialog(), "accuraterip-submit"),
            (CopyRangeDialog(), "copy-range"),
            (CDInformationDialog(), "cd-information"),
            (CompressionQueueDialog(), "compression-queue"),
        )

        for widget, name in previews:
            capture(widget, name)
            widget.close()

    print(
        f"Style: {app.style().objectName()}; "
        f"appearance: {app.styleHints().colorScheme().name}"
    )
    print(f"UI screenshots saved to {args.output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
