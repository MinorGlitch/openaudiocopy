"""Build native installers on their target OS using the locked packaging group."""

import argparse
import hashlib
import json
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.request
from importlib.metadata import distribution
from pathlib import Path

from check_frozen import check_frozen

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "build/installers"
FROZEN = WORK / "frozen"
OUTPUT = ROOT / "dist/installers"
APP_ID = "io.github.MinorGlitch.OpenAudioCopy"
APPIMAGETOOL_URL = (
    "https://github.com/AppImage/appimagetool/releases/download/1.9.1/"
    "appimagetool-x86_64.AppImage"
)
APPIMAGETOOL_SHA256 = "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"


def run(*command: str | Path, env: dict[str, str] | None = None) -> None:
    subprocess.run([str(item) for item in command], cwd=ROOT, env=env, check=True)


def fresh_directory(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)


def bundle() -> Path:
    for name in (
        "openaudiocopy",
        "openaudiocopy-kernels",
        "openaudiocopy-sqlce",
        "openaudiocopy-flac",
        "openaudiocopy-mp3",
        "openaudiocopy-alac",
        "openaudiocopy-opus",
        "openaudiocopy-writer",
    ):
        direct_url = distribution(name).read_text("direct_url.json")
        if direct_url and json.loads(direct_url).get("dir_info", {}).get("editable"):
            raise RuntimeError(
                "Packaging requires installed wheels. Run uv sync --locked "
                "--group packaging --no-editable, then use uv run --no-sync."
            )

    run(
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        FROZEN,
        "--workpath",
        WORK / "pyinstaller",
        ROOT / "packaging/openaudiocopy.spec",
    )
    if sys.platform == "darwin":
        return FROZEN / "OpenAudioCopy.app/Contents/MacOS/openaudiocopy"
    suffix = ".exe" if sys.platform == "win32" else ""
    return FROZEN / "OpenAudioCopy" / f"openaudiocopy{suffix}"


def macos_installer(stem: str, version: str) -> Path:
    application = FROZEN / "OpenAudioCopy.app"
    manifest_path = application / "Contents/Info.plist"
    with manifest_path.open("rb") as stream:
        manifest = plistlib.load(stream)
    with (ROOT / "packaging/macos/Info.plist").open("rb") as stream:
        expected = plistlib.load(stream)
    expected.update(CFBundleVersion=version, CFBundleShortVersionString=version)
    for key, value in expected.items():
        if manifest.get(key) != value:
            raise RuntimeError(f"Incorrect macOS manifest value for {key}")
    run("plutil", "-lint", manifest_path)
    run("codesign", "--verify", "--deep", "--strict", application)

    stage = WORK / "dmg"
    fresh_directory(stage)
    shutil.copytree(application, stage / application.name, symlinks=True)
    (stage / "Applications").symlink_to("/Applications", target_is_directory=True)
    destination = OUTPUT / f"{stem}.dmg"
    run(
        "hdiutil",
        "create",
        "-volname",
        "OpenAudioCopy",
        "-srcfolder",
        stage,
        "-format",
        "UDZO",
        "-ov",
        destination,
    )
    run("hdiutil", "verify", destination)
    return destination


def windows_installer(version: str, compiler: str) -> Path:
    run(
        compiler,
        f"/DAppVersion={version}",
        f"/DSourceDir={FROZEN / 'OpenAudioCopy'}",
        f"/DOutputDir={OUTPUT}",
        ROOT / "packaging/windows/installer.iss",
    )
    return OUTPUT / f"OpenAudioCopy-{version}-windows-x86_64-setup.exe"


def desktop_files(destination: Path) -> None:
    for suffix in ("desktop", "metainfo.xml"):
        source = ROOT / "packaging/linux" / f"{APP_ID}.{suffix}"
        shutil.copy2(source, destination / source.name)
    shutil.copy2(
        ROOT / "assets/branding/png/openaudiocopy-256.png",
        destination / "openaudiocopy.png",
    )


def appimage(stem: str) -> Path:
    stage = WORK / "OpenAudioCopy.AppDir"
    fresh_directory(stage)
    shutil.copytree(
        FROZEN / "OpenAudioCopy", stage / "usr/lib/openaudiocopy", symlinks=True
    )
    desktop_files(stage)
    (stage / "openaudiocopy.png").rename(stage / f"{APP_ID}.png")
    (stage / ".DirIcon").symlink_to(f"{APP_ID}.png")
    launcher = stage / "AppRun"
    launcher.write_text(
        '#!/bin/sh\nHERE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\n'
        'exec "$HERE/usr/lib/openaudiocopy/openaudiocopy" "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    commands = stage / "usr/bin"
    commands.mkdir(parents=True)
    (commands / "openaudiocopy").symlink_to("../lib/openaudiocopy/openaudiocopy")
    metadata = stage / "usr/share/metainfo"
    metadata.mkdir(parents=True)
    (stage / f"{APP_ID}.metainfo.xml").rename(metadata / f"{APP_ID}.metainfo.xml")

    tool = WORK / "appimagetool.AppImage"
    if not tool.exists():
        with urllib.request.urlopen(APPIMAGETOOL_URL, timeout=60) as response:
            tool.write_bytes(response.read())
    if hashlib.sha256(tool.read_bytes()).hexdigest() != APPIMAGETOOL_SHA256:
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
    runtime = WORK / "appimage-runtime"
    runtime.write_bytes(tool.read_bytes()[: int(offset.stdout.strip())])
    destination = OUTPUT / f"{stem}.AppImage"
    run(
        tool,
        "--appimage-extract-and-run",
        "--runtime-file",
        runtime,
        stage,
        destination,
        env={**os.environ, "ARCH": "x86_64"},
    )
    return destination


def prepare_flatpak(application: Path) -> Path:
    stage = WORK / "flatpak-source"
    fresh_directory(stage)
    shutil.copytree(application, stage / "bundle", symlinks=True)
    desktop_files(stage)
    manifest = stage / f"{APP_ID}.json"
    shutil.copy2(ROOT / "packaging/linux/flatpak.json", manifest)

    return manifest


def flatpak(stem: str) -> Path:
    manifest = prepare_flatpak(FROZEN / "OpenAudioCopy")
    run(
        "flatpak-builder",
        "--force-clean",
        "--user",
        "--disable-rofiles-fuse",
        "--install-deps-from=flathub",
        f"--repo={WORK / 'flatpak-repo'}",
        WORK / "flatpak-build",
        manifest,
    )
    destination = OUTPUT / f"{stem}.flatpak"
    run(
        "flatpak",
        "build-bundle",
        "--arch=x86_64",
        "--runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo",
        WORK / "flatpak-repo",
        destination,
        APP_ID,
        "master",
    )
    return destination


def linux_installers(stem: str, formats: list[str]) -> list[Path]:
    installers = []
    if "tar" in formats:
        archive = OUTPUT / f"{stem}.tar.gz"
        with tarfile.open(archive, "w:gz") as output:
            output.add(FROZEN / "OpenAudioCopy", arcname="OpenAudioCopy")
        installers.append(archive)
    if "appimage" in formats:
        installers.append(appimage(stem))
    if "flatpak" in formats:
        installers.append(flatpak(stem))
    return installers


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-only", action="store_true")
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
        choices=("tar", "appimage", "flatpak"),
        default=["tar", "appimage"],
    )
    args = parser.parse_args()
    if args.prepare_flatpak:
        prepare_flatpak(args.prepare_flatpak.resolve())
        return

    architecture = platform.machine().lower()
    if architecture == "amd64":
        architecture = "x86_64"
    if sys.platform not in ("darwin", "win32", "linux"):
        parser.error("Build on macOS, Windows or Linux")
    if sys.platform != "darwin" and architecture != "x86_64":
        parser.error("Windows and Linux packaging currently supports x86_64")

    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    system = {"darwin": "macos", "win32": "windows", "linux": "linux"}[sys.platform]
    stem = f"OpenAudioCopy-{version}-{system}-{architecture}"
    OUTPUT.mkdir(parents=True, exist_ok=True)
    executable = bundle()
    check_frozen([str(executable)])
    if args.bundle_only:
        return

    if sys.platform == "darwin":
        installers = [macos_installer(stem, version)]
    elif sys.platform == "win32":
        installers = [windows_installer(version, args.iscc)]
    else:
        installers = linux_installers(stem, args.linux_formats)

    checksums = []
    for installer in installers:
        with installer.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        checksums.append(f"{digest}  {installer.name}\n")
    (OUTPUT / f"{stem}-SHA256SUMS.txt").write_text("".join(checksums), encoding="utf-8")
    (OUTPUT / f"{stem}-build.json").write_text(
        json.dumps(
            {
                "version": version,
                "platform": system,
                "architecture": architecture,
                "python": platform.python_version(),
                "installers": [p.name for p in installers],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
