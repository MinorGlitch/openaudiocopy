"""Install and smoke-test packages on disposable CI runners only."""

import argparse
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from build_installers import APP_ID, APPLICATION, DRIVE_CHECK, Product
from check_frozen import check_frozen

FORMATS = (".dmg", ".exe", ".zip", ".AppImage", ".flatpak", ".tar.gz")


def run(*command: str | Path) -> None:
    subprocess.run([str(item) for item in command], check=True, timeout=300)


def product_of(package: Path) -> Product:
    if package.name.startswith(f"{DRIVE_CHECK.prefix}-"):
        return DRIVE_CHECK
    return APPLICATION


def check_disk_image(product: Product, package: Path, root: Path) -> None:
    mount = root / "mounted"
    mount.mkdir()
    run("hdiutil", "attach", package, "-readonly", "-nobrowse", "-mountpoint", mount)
    try:
        application = root / product.app_bundle
        shutil.copytree(mount / product.app_bundle, application, symlinks=True)
    finally:
        run("hdiutil", "detach", mount)
    program = application / "Contents/MacOS" / product.executable
    check_frozen([str(program)])


def check_windows_installer(product: Product, package: Path, root: Path) -> None:
    destination = root / "installed"
    run(
        package,
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/NORESTART",
        "/SP-",
        f"/DIR={destination}",
        f"/LOG={root / 'setup.log'}",
    )
    try:
        check_frozen([str(destination / f"{product.executable}.exe")])
    finally:
        uninstall(destination)


def uninstall(destination: Path) -> None:
    """Uninstall, and wait until the uninstaller has removed the installation.

    Inno Setup's uninstaller copies itself to a temporary file, starts that copy
    and returns at once; the copy then removes the files.
    """
    run(destination / "unins000.exe", "/VERYSILENT", "/NORESTART")
    deadline = time.monotonic() + 120
    while destination.exists():
        if time.monotonic() > deadline:
            left = sorted(path.name for path in destination.iterdir())
            raise RuntimeError(f"The uninstaller left {destination}: {left}")
        time.sleep(0.5)


def check_package(package: Path) -> None:
    product = product_of(package)
    with tempfile.TemporaryDirectory(prefix="openaudiocopy-install-") as temporary:
        root = Path(temporary)
        if package.suffix == ".dmg":
            check_disk_image(product, package, root)
        elif package.suffix == ".exe":
            check_windows_installer(product, package, root)
        elif package.suffix == ".zip":
            with zipfile.ZipFile(package) as archive:
                archive.extractall(root)
            check_frozen([str(root / product.folder / f"{product.executable}.exe")])
        elif package.name.endswith(".tar.gz"):
            # System tar preserves executable modes and PyInstaller's relative links.
            run("tar", "-xzf", package, "-C", root)
            check_frozen([str(root / product.folder / product.executable)])
        elif package.suffix == ".AppImage":
            check_frozen([str(package), "--appimage-extract-and-run"])
        elif package.suffix == ".flatpak":
            run("flatpak", "install", "--user", "--noninteractive", "-y", package)
            check_frozen(
                [
                    "flatpak",
                    "run",
                    "--env=QT_QPA_PLATFORM=offscreen",
                    APP_ID,
                ]
            )
        else:
            raise ValueError(f"Unknown package format: {package}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    # Each program's packages are in a folder of their own.
    packages = sorted(
        path
        for path in args.directory.resolve().rglob("*")
        if path.is_file() and path.name.endswith(FORMATS)
    )
    if not packages:
        parser.error("No packages found")
    for package in packages:
        print(f"Checking installed {package.name}", flush=True)
        check_package(package)


if __name__ == "__main__":
    main()
