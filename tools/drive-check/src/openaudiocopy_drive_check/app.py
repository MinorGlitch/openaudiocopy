"""Start Drive Check: `openaudiocopy-drive-check`, or `python -m` the package."""

import argparse
import os
import sys

from PySide6.QtWidgets import QApplication

from openaudiocopy.demo.catalog import VIRTUAL_DISCS, Scenario

from .window import DriveCheckWindow


def parse_arguments(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="openaudiocopy-drive-check",
        description="Exercise OpenAudioCopy's drive code on a real or virtual drive",
    )
    parser.add_argument(
        "--virtual",
        action="store_true",
        help="Start with the virtual drive selected (a dry run without hardware)",
    )
    parser.add_argument(
        "--virtual-album",
        choices=[album.key for album in VIRTUAL_DISCS],
        default="quick",
        help="The virtual drive's disc",
    )
    parser.add_argument(
        "--virtual-condition",
        choices=[scenario.name.lower() for scenario in Scenario],
        default="clean",
        help="The virtual drive's and disc's condition",
    )
    parser.add_argument(
        "--real-timing",
        action="store_true",
        help="Read the virtual disc with simulated drive timing",
    )
    return parser.parse_args(arguments)


def main() -> int:
    options = parse_arguments()
    if not options.real_timing:
        # The virtual drive answers at once unless real timing is asked for.
        os.environ.setdefault("OPENAUDIOCOPY_VIRTUAL_FAST", "1")

    app = QApplication(sys.argv[:1])
    app.setApplicationName("OpenAudioCopy Drive Check")
    app.setOrganizationName("OpenAudioCopy")
    window = DriveCheckWindow(
        virtual_album=options.virtual_album,
        virtual_scenario=Scenario[options.virtual_condition.upper()],
        start_virtual=options.virtual,
    )
    window.show()
    return app.exec()
