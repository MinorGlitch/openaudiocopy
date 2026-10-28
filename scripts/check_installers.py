"""Install and smoke-test artifacts on disposable CI runners only."""

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

from check_frozen import check_frozen

APP_ID = "io.github.MinorGlitch.OpenAudioCopy"


def run(*command: str | Path) -> None:
    subprocess.run([str(item) for item in command], check=True, timeout=300)


def check_installer(artifact: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="openaudiocopy-install-") as temporary:
        root = Path(temporary)
        if artifact.suffix == ".dmg":
            mount = root / "mounted"
            mount.mkdir()
            run(
                "hdiutil",
                "attach",
                artifact,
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
        elif artifact.suffix == ".exe":
            destination = root / "installed"
            run(
                artifact,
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
        elif artifact.name.endswith(".tar.gz"):
            # System tar preserves executable modes and PyInstaller's relative links.
            run("tar", "-xzf", artifact, "-C", root)
            check_frozen([str(root / "OpenAudioCopy/openaudiocopy")])
        elif artifact.suffix == ".AppImage":
            check_frozen([str(artifact), "--appimage-extract-and-run"])
        elif artifact.suffix == ".flatpak":
            run("flatpak", "install", "--user", "--noninteractive", "-y", artifact)
            check_frozen(
                [
                    "flatpak",
                    "run",
                    "--env=QT_QPA_PLATFORM=offscreen",
                    APP_ID,
                ]
            )
        else:
            raise ValueError(f"Unknown installer format: {artifact}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    artifacts = sorted(
        path
        for path in args.directory.resolve().iterdir()
        if path.suffix in (".dmg", ".exe", ".AppImage", ".flatpak")
        or path.name.endswith(".tar.gz")
    )
    if not artifacts:
        parser.error("No installers found")
    for artifact in artifacts:
        print(f"Checking installed {artifact.name}", flush=True)
        check_installer(artifact)


if __name__ == "__main__":
    main()
