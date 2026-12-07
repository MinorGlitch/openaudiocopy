"""Run the bundled vendor command helper from a packaged program.

pkexec starts the packaged program as root with --vendor-helper. The program
then runs only the helper script, which uses the standard library, before any
of OpenAudioCopy is imported.
"""

import runpy
import sys
from pathlib import Path

# Where the specs place the script inside the bundle.
BUNDLED = Path("openaudiocopy/devices/hardware/linux/vendor_helper.py")


def main(arguments: list[str]) -> int:
    script = Path(getattr(sys, "_MEIPASS", ".")) / BUNDLED
    sys.argv = [str(script), *arguments]
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as stop:
        return int(stop.code or 0)
    return 0
