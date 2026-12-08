"""Build OpenAudioCopy's and Drive Check's packages on their target OS.

Run it with the locked packaging group installed from wheels:

    uv sync --locked --no-dev --group packaging --no-editable
    uv run --no-sync python scripts/build_installers.py

Each run builds for the machine's own architecture:

- Linux, x86_64 or aarch64: a tar.gz and an AppImage of each program. The
  AppImage carries every library it needs; the tar.gz uses the distribution's
  own system libraries, like a distribution's package.
- Windows, x86_64 or arm64: OpenAudioCopy's installer and Drive Check as a
  portable zip.
- macOS, arm64 or x86_64: the app bundles. `--macos-universal` then fuses an
  arm64 and an x86_64 build into universal bundles, each in a disk image.
"""

import argparse
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import distribution
from pathlib import Path

from check_frozen import check_frozen
from macos_universal import fuse, sign

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "build/installers"
FROZEN = WORK / "frozen"
# The Linux tar.gz programs, frozen without the system's libraries.
FROZEN_FOR_SYSTEM = WORK / "frozen-system"
# Tells the specs to leave out the system's libraries (packaging/bundle_parts.py).
SYSTEM_LIBRARIES = "OPENAUDIOCOPY_SYSTEM_LIBRARIES"
OUTPUT = ROOT / "dist/installers"
APP_ID = "io.github.MinorGlitch.OpenAudioCopy"
# appimagetool 1.9.1 for each Linux architecture, pinned by its release digest.
APPIMAGETOOL = {
    "x86_64": (
        "https://github.com/AppImage/appimagetool/releases/download/1.9.1/"
        "appimagetool-x86_64.AppImage",
        "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0",
    ),
    "aarch64": (
        "https://github.com/AppImage/appimagetool/releases/download/1.9.1/"
        "appimagetool-aarch64.AppImage",
        "f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158",
    ),
}
# Workspace packages that must be installed as wheels, not editable checkouts.
WHEELS = (
    "openaudiocopy",
    "openaudiocopy-kernels",
    "openaudiocopy-sqlce",
    "openaudiocopy-flac",
    "openaudiocopy-mp3",
    "openaudiocopy-alac",
    "openaudiocopy-opus",
    "openaudiocopy-writer",
    "openaudiocopy-drive-check",
)


@dataclass(frozen=True, slots=True)
class Product:
    key: str
    title: str
    spec: str
    # PyInstaller's output folder and program name.
    folder: str
    executable: str
    app_bundle: str
    # The start of every package file name.
    prefix: str
    desktop_id: str


APPLICATION = Product(
    key="app",
    title="OpenAudioCopy",
    spec="openaudiocopy.spec",
    folder="OpenAudioCopy",
    executable="openaudiocopy",
    app_bundle="OpenAudioCopy.app",
    prefix="OpenAudioCopy",
    desktop_id=APP_ID,
)
DRIVE_CHECK = Product(
    key="drive-check",
    title="OpenAudioCopy Drive Check",
    spec="drive-check.spec",
    folder="OpenAudioCopyDriveCheck",
    executable="openaudiocopy-drive-check",
    app_bundle="OpenAudioCopy Drive Check.app",
    prefix="OpenAudioCopy-DriveCheck",
    desktop_id=f"{APP_ID}.DriveCheck",
)
PRODUCTS = {product.key: product for product in (APPLICATION, DRIVE_CHECK)}


def output(product: Product) -> Path:
    """Each program's packages, checksums and build record have their own folder."""
    folder = OUTPUT / product.key
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def run(*command: str | Path, env: dict[str, str] | None = None) -> None:
    subprocess.run([str(item) for item in command], cwd=ROOT, env=env, check=True)


def fresh_directory(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)


def system_and_architecture() -> tuple[str, str]:
    """The platform and architecture names the package files carry."""
    system = {"darwin": "macos", "win32": "windows", "linux": "linux"}[sys.platform]
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64"):
        return system, "x86_64"
    if machine in ("arm64", "aarch64"):
        return system, "aarch64" if system == "linux" else "arm64"
    raise RuntimeError(f"Unsupported architecture: {machine}")


def require_wheels() -> None:
    for name in WHEELS:
        direct_url = distribution(name).read_text("direct_url.json")
        if direct_url and json.loads(direct_url).get("dir_info", {}).get("editable"):
            raise RuntimeError(
                "Packaging requires installed wheels. Run uv sync --locked --no-dev "
                "--group packaging --no-editable, then use uv run --no-sync."
            )


def frozen_program(product: Product, frozen: Path = FROZEN) -> Path:
    if sys.platform == "darwin":
        return frozen / product.app_bundle / "Contents/MacOS" / product.executable
    suffix = ".exe" if sys.platform == "win32" else ""
    return frozen / product.folder / f"{product.executable}{suffix}"


def write_build_info() -> None:
    """Record the build day, which the title bar shows beside the version.

    SOURCE_DATE_EPOCH, when set, fixes the day for a reproducible build.
    """
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch:
        built = datetime.fromtimestamp(int(epoch), UTC)
    else:
        built = datetime.now(UTC)
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "build-info.json").write_text(
        json.dumps({"version": version(), "date": built.date().isoformat()}) + "\n",
        encoding="utf-8",
    )


def apple_version(version: str) -> str:
    """Apple's bundle versions hold numbers only: 0.1.0b1 becomes 0.1.0."""
    match = re.match(r"\d+(?:\.\d+)*", version)
    if match is None:
        raise ValueError(f"Not a release version: {version}")
    return match.group(0)


def bundle(product: Product, *, system_libraries: bool = False) -> Path:
    """Freeze one program; with `system_libraries`, for the Linux tar.gz."""
    frozen = FROZEN_FOR_SYSTEM if system_libraries else FROZEN
    environment = os.environ.copy()
    environment.pop(SYSTEM_LIBRARIES, None)
    if system_libraries:
        environment[SYSTEM_LIBRARIES] = "1"
    work = (
        WORK
        / "pyinstaller"
        / (f"{product.key}-system" if system_libraries else product.key)
    )
    run(
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        frozen,
        "--workpath",
        work,
        ROOT / "packaging" / product.spec,
        env=environment,
    )
    return frozen_program(product, frozen)


def check_linked_libraries(folder: Path) -> None:
    """Fail when a packaged Linux binary links a library the bundle lacks.

    PyInstaller only warns when it cannot find a library on the build machine,
    and the package then silently depends on the user's system having it. The
    build machine must have every library the programs link to installed.
    """
    environment = os.environ.copy()
    environment["LD_LIBRARY_PATH"] = str(folder / "_internal")
    missing: set[str] = set()
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                continue
        linked = subprocess.run(
            ["ldd", str(path)], capture_output=True, text=True, env=environment
        )
        for line in linked.stdout.splitlines():
            if "not found" in line:
                library = line.split()[0]
                missing.add(f"{library}, linked by {path.relative_to(folder)}")
    if missing:
        raise RuntimeError(
            "Install these libraries on the build machine:\n"
            + "\n".join(sorted(missing))
        )


# macOS


def check_macos_manifest(product: Product, application: Path, version: str) -> None:
    manifest_path = application / "Contents/Info.plist"
    with manifest_path.open("rb") as stream:
        manifest = plistlib.load(stream)
    if manifest.get("CFBundleShortVersionString") != apple_version(version):
        raise RuntimeError(f"{product.title}'s manifest has the wrong version")
    if manifest.get("CFBundleExecutable") != product.executable:
        raise RuntimeError(f"{product.title}'s manifest names the wrong program")
    run("plutil", "-lint", manifest_path)
    run("codesign", "--verify", "--deep", "--strict", application)


def disk_image(product: Product, application: Path, stem: str) -> Path:
    stage = WORK / "dmg" / product.key
    fresh_directory(stage)
    shutil.copytree(application, stage / application.name, symlinks=True)
    (stage / "Applications").symlink_to("/Applications", target_is_directory=True)
    destination = output(product) / f"{stem}.dmg"
    run(
        "hdiutil",
        "create",
        "-volname",
        product.title,
        "-srcfolder",
        stage,
        "-format",
        "UDZO",
        "-ov",
        destination,
    )
    run("hdiutil", "verify", destination)
    return destination


def universal_disk_images(
    arm: Path, intel: Path, version: str
) -> list[tuple[Product, Path]]:
    """Fuse two frozen trees, as `--bundle-only` left them, into universal images."""
    images = []
    for product in PRODUCTS.values():
        application = WORK / "universal" / product.app_bundle
        report = fuse(arm / product.app_bundle, intel / product.app_bundle, application)
        for name in report.one_sided:
            print(f"{product.title}: only one architecture has {name}", flush=True)
        for name in report.differing:
            print(f"{product.title}: kept the arm64 copy of {name}", flush=True)
        sign(application)
        check_macos_manifest(product, application, version)
        program = application / "Contents/MacOS" / product.executable
        check_frozen([str(program)])
        if rosetta_available():
            check_frozen(["arch", "-x86_64", str(program)])
        stem = f"{product.prefix}-{version}-macos-universal"
        images.append((product, disk_image(product, application, stem)))
    return images


def rosetta_available() -> bool:
    result = subprocess.run(["arch", "-x86_64", "/usr/bin/true"], check=False)
    return result.returncode == 0


# Windows


def windows_installer(version: str, architecture: str, compiler: str) -> Path:
    run(
        compiler,
        f"/DAppVersion={version}",
        f"/DAppNumber={apple_version(version)}",
        f"/DAppArch={architecture}",
        f"/DSourceDir={FROZEN / APPLICATION.folder}",
        f"/DOutputDir={output(APPLICATION)}",
        ROOT / "packaging/windows/installer.iss",
    )
    return (
        output(APPLICATION)
        / f"OpenAudioCopy-{version}-windows-{architecture}-setup.exe"
    )


def portable_zip(product: Product, stem: str) -> Path:
    destination = output(product) / f"{stem}.zip"
    source = FROZEN / product.folder
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            archive.write(path, Path(product.folder) / path.relative_to(source))
    return destination


# Linux


def desktop_entry(product: Product, destination: Path) -> None:
    """The desktop file and metadata an AppImage carries at its root."""
    if product is APPLICATION:
        for suffix in ("desktop", "metainfo.xml"):
            source = ROOT / "packaging/linux" / f"{APP_ID}.{suffix}"
            shutil.copy2(source, destination / source.name)
    else:
        (destination / f"{product.desktop_id}.desktop").write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            f"Name={product.title}\n"
            "Comment=Test OpenAudioCopy's drive functions on a real drive\n"
            f"Exec={product.executable}\n"
            f"Icon={product.desktop_id}\n"
            "Terminal=false\n"
            "Categories=AudioVideo;Audio;Utility;\n",
            encoding="utf-8",
        )
    shutil.copy2(
        ROOT / "assets/branding/png/openaudiocopy-256.png",
        destination / f"{product.desktop_id}.png",
    )


def appimagetool(architecture: str) -> tuple[Path, Path]:
    """The checksum-pinned tool and the runtime it carries, for this machine."""
    url, digest = APPIMAGETOOL[architecture]
    tool = WORK / f"appimagetool-{architecture}.AppImage"
    if not tool.exists():
        with urllib.request.urlopen(url, timeout=60) as response:
            tool.write_bytes(response.read())
    if hashlib.sha256(tool.read_bytes()).hexdigest() != digest:
        raise RuntimeError("appimagetool checksum mismatch; remove the cached download")
    tool.chmod(0o755)
    # Reuse the runtime from this checksum-pinned AppImage. Without --runtime-file,
    # appimagetool downloads the mutable continuous runtime during every build.
    offset = subprocess.run(
        [str(tool), "--appimage-offset"],
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    runtime = WORK / f"appimage-runtime-{architecture}"
    runtime.write_bytes(tool.read_bytes()[: int(offset.stdout.strip())])
    return tool, runtime


def appimage(product: Product, stem: str, architecture: str) -> Path:
    stage = WORK / f"{product.folder}.AppDir"
    fresh_directory(stage)
    library = f"usr/lib/{product.executable}"
    shutil.copytree(FROZEN / product.folder, stage / library, symlinks=True)
    desktop_entry(product, stage)
    (stage / ".DirIcon").symlink_to(f"{product.desktop_id}.png")
    launcher = stage / "AppRun"
    launcher.write_text(
        '#!/bin/sh\nHERE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\n'
        f'exec "$HERE/{library}/{product.executable}" "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    commands = stage / "usr/bin"
    commands.mkdir(parents=True)
    (commands / product.executable).symlink_to(
        f"../lib/{product.executable}/{product.executable}"
    )
    metainfo = stage / f"{product.desktop_id}.metainfo.xml"
    if metainfo.exists():
        metadata = stage / "usr/share/metainfo"
        metadata.mkdir(parents=True)
        metainfo.rename(metadata / metainfo.name)

    tool, runtime = appimagetool(architecture)
    destination = output(product) / f"{stem}.AppImage"
    run(
        tool,
        "--appimage-extract-and-run",
        "--runtime-file",
        runtime,
        stage,
        destination,
        env={**os.environ, "ARCH": architecture},
    )
    return destination


def tar_archive(product: Product, stem: str) -> Path:
    destination = output(product) / f"{stem}.tar.gz"
    with tarfile.open(destination, "w:gz") as archive:
        archive.add(FROZEN_FOR_SYSTEM / product.folder, arcname=product.folder)
    return destination


def prepare_flatpak(application: Path) -> Path:
    """Stage a Linux bundle for flatpak-builder; not built in CI for now."""
    stage = WORK / "flatpak-source"
    fresh_directory(stage)
    shutil.copytree(application, stage / "bundle", symlinks=True)
    desktop_entry(APPLICATION, stage)
    (stage / f"{APP_ID}.png").rename(stage / "openaudiocopy.png")
    manifest = stage / f"{APP_ID}.json"
    shutil.copy2(ROOT / "packaging/linux/flatpak.json", manifest)
    return manifest


# Results


def record(
    product: Product, installers: list[Path], system: str, architecture: str
) -> None:
    """Write one program's checksums and a description of its build beside it."""
    stem = f"{product.prefix}-{version()}-{system}-{architecture}"
    checksums = []
    for installer in installers:
        with installer.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        checksums.append(f"{digest}  {installer.name}\n")
    folder = output(product)
    (folder / f"{stem}-SHA256SUMS.txt").write_text("".join(checksums), encoding="utf-8")
    (folder / f"{stem}-build.json").write_text(
        json.dumps(
            {
                "product": product.key,
                "version": version(),
                "platform": system,
                "architecture": architecture,
                "python": platform.python_version(),
                "installers": [path.name for path in installers],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--product",
        choices=(*PRODUCTS, "all"),
        default="all",
        help="Build OpenAudioCopy, Drive Check or both",
    )
    parser.add_argument("--bundle-only", action="store_true")
    parser.add_argument(
        "--macos-universal",
        nargs=2,
        type=Path,
        metavar=("ARM64", "X86_64"),
        help="Fuse two frozen folders from --bundle-only into universal images",
    )
    parser.add_argument(
        "--prepare-flatpak",
        type=Path,
        metavar="APPLICATION",
        help="Stage an existing Linux executable bundle for flatpak-builder",
    )
    parser.add_argument("--iscc", default="iscc", help="Path to Inno Setup ISCC.exe")
    parser.add_argument(
        "--linux-formats",
        nargs="+",
        choices=("tar", "appimage"),
        default=["tar", "appimage"],
    )
    args = parser.parse_args()
    if sys.platform not in ("darwin", "win32", "linux"):
        parser.error("Build on macOS, Windows or Linux")
    if args.prepare_flatpak:
        prepare_flatpak(args.prepare_flatpak.resolve())
        return

    OUTPUT.mkdir(parents=True, exist_ok=True)
    if args.macos_universal:
        if sys.platform != "darwin":
            parser.error("Fuse universal bundles on macOS")
        arm, intel = (path.resolve() for path in args.macos_universal)
        for product, image in universal_disk_images(arm, intel, version()):
            record(product, [image], "macos", "universal")
        return

    system, architecture = system_and_architecture()
    products = (
        list(PRODUCTS.values()) if args.product == "all" else [PRODUCTS[args.product]]
    )
    require_wheels()
    write_build_info()
    for product in products:
        check_frozen([str(bundle(product))])
        if system == "linux":
            check_linked_libraries(FROZEN / product.folder)
        if system == "linux" and "tar" in args.linux_formats and not args.bundle_only:
            check_frozen([str(bundle(product, system_libraries=True))])
    if args.bundle_only:
        return

    for product in products:
        installers: list[Path] = []
        stem = f"{product.prefix}-{version()}-{system}-{architecture}"
        if system == "macos":
            application = FROZEN / product.app_bundle
            check_macos_manifest(product, application, version())
            installers.append(disk_image(product, application, stem))
        elif system == "windows":
            if product is APPLICATION:
                installers.append(windows_installer(version(), architecture, args.iscc))
            else:
                installers.append(portable_zip(product, stem))
        else:
            if "tar" in args.linux_formats:
                installers.append(tar_archive(product, stem))
            if "appimage" in args.linux_formats:
                installers.append(appimage(product, stem, architecture))
        record(product, installers, system, architecture)


if __name__ == "__main__":
    main()
