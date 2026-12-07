"""Create the application and start the Qt event loop."""

import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from openaudiocopy.demo.catalog import VIRTUAL_DISCS, Scenario
from openaudiocopy.ui.icons import icon
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.shutdown_signals import shutdown_on_signals
from openaudiocopy.ui.storage import default_preferences
from openaudiocopy.ui.theme import apply_preferences


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenAudioCopy desktop interface")
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--demo", action="store_true", help="Load the virtual CD workspace"
    )
    source.add_argument(
        "--virtual-disc",
        action="store_true",
        help="Load the virtual CD workspace",
    )
    parser.add_argument(
        "--virtual-album",
        choices=[album.key for album in VIRTUAL_DISCS],
        default="horizons",
        help="Virtual album: full length, short tests or CD Extra",
    )
    parser.add_argument(
        "--virtual-condition",
        choices=[item.name.lower() for item in Scenario],
        default="clean",
        help="Virtual drive and service conditions",
    )
    args = parser.parse_args()

    app = QApplication(sys.argv[:1])
    app.setApplicationName("OpenAudioCopy")
    app.setOrganizationName("OpenAudioCopy")
    app.setWindowIcon(icon("openaudiocopy"))
    settings = default_preferences()
    apply_preferences(settings)
    window = MainWindow(demo=False, settings=settings)

    virtual = args.virtual_disc or args.demo
    with shutdown_on_signals(window.close_for_signal):
        if virtual:
            window.controller.load_virtual(
                args.virtual_album,
                Scenario[args.virtual_condition.upper()],
            )

        window.show()
        QTimer.singleShot(
            0,
            lambda: window.controller.show_startup_notices(offer_setup=not virtual),
        )
        return app.exec()
