"""Run a frozen executable from outside the checkout; also accepts flatpak run."""

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path


def check_frozen(command: list[str]) -> None:
    environment = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
        environment.pop(key, None)
    environment["QT_QPA_PLATFORM"] = "offscreen"
    environment["OPENAUDIOCOPY_VIRTUAL_FAST"] = "1"

    with tempfile.TemporaryDirectory(prefix="openaudiocopy-installed-") as temporary:
        root = Path(temporary)
        report = root / "result.json"
        if command[:2] == ["flatpak", "run"]:
            # Flatpak has a private /tmp, even when host filesystem access is enabled.
            command = [*command[:2], f"--filesystem={root}", *command[2:]]

        result = subprocess.run(
            [*command, "--packaging-smoke-test", str(report)],
            cwd=root,
            env=environment,
            check=False,
            timeout=180,
        )
        if not report.is_file():
            raise RuntimeError(
                f"Packaged app exited {result.returncode} without a report"
            )

        status = json.loads(report.read_text(encoding="utf-8"))
        if result.returncode or status != {"ok": True}:
            raise RuntimeError(f"Packaged application smoke test failed: {status}")

    print(
        "Packaged Qt, virtual discs, FLAC/MP3/ALAC/Opus, "
        "AccurateRip and SQLCE worker passed."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.command:
        parser.error("Provide the executable path or a flatpak run command")
    check_frozen(args.command)


if __name__ == "__main__":
    main()
