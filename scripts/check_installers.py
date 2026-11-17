"""Install and smoke-test installers on disposable CI runners only."""

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from check_frozen import check_frozen

APP_ID = "io.github.MinorGlitch.OpenAudioCopy"


def run(*command: str | Path) -> None:
    subprocess.run([str(item) for item in command], check=True, timeout=300)


def check_installer(installer: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="openaudiocopy-install-") as temporary:
        root = Path(temporary)
        if installer.suffix == ".dmg":
            mount = root / "mounted"
            mount.mkdir()
            run(
                "hdiutil",
                "attach",
                installer,
                "-readonly",
                "-nobrowse",
                "-mountpoint",
                mount,
            )
            try:
                application = root / "OpenAudioCopy.app"
                shutil.copytree(mount / application.name, application, symlinks=True)
                check_frozen([str(application / "Contents/MacOS/openaudiocopy")])
            finally:
                run("hdiutil", "detach", mount)
        elif installer.suffix == ".exe":
            destination = root / "installed"
            run(
                installer,
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                "/SP-",
                f"/DIR={destination}",
                f"/LOG={root / 'setup.log'}",
            )
            try:
                check_frozen([str(destination / "openaudiocopy.exe")])
            finally:
                run(destination / "unins000.exe", "/VERYSILENT", "/NORESTART")
        elif installer.name.endswith(".tar.gz"):
            # System tar preserves executable modes and PyInstaller's relative links.
            run("tar", "-xzf", installer, "-C", root)
            check_frozen([str(root / "OpenAudioCopy/openaudiocopy")])
        elif installer.suffix == ".AppImage":
            check_frozen([str(installer), "--appimage-extract-and-run"])
        elif installer.suffix == ".flatpak":
            run("flatpak", "install", "--user", "--noninteractive", "-y", installer)
            check_frozen(
                [
                    "flatpak",
                    "run",
                    "--env=QT_QPA_PLATFORM=offscreen",
                    APP_ID,
                ]
            )
        else:
            raise ValueError(f"Unknown installer format: {installer}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    installers = sorted(
        path
        for path in args.directory.resolve().iterdir()
        if path.suffix in (".dmg", ".exe", ".AppImage", ".flatpak")
        or path.name.endswith(".tar.gz")
    )
    if not installers:
        parser.error("No installers found")
    for installer in installers:
        print(f"Checking installed {installer.name}", flush=True)
        check_installer(installer)


if __name__ == "__main__":
    main()
