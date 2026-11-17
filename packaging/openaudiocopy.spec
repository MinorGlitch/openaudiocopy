"""Native application bundle; run through scripts/build_installers.py."""

import plistlib
import sys
import sysconfig
import tomllib
from importlib.metadata import distribution
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

root = Path(SPECPATH).parent
project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
datas = copy_metadata("openaudiocopy", recursive=True)
for package in (
    "openaudiocopy",
    "openaudiocopy_kernels",
    "openaudiocopy_flac",
    "openaudiocopy_mp3",
    "openaudiocopy_alac",
    "openaudiocopy_opus",
    "openaudiocopy_writer",
    "sqlce",
):
    datas += collect_data_files(package, excludes=["bin/*"])

if sys.platform == "darwin":
    datas += collect_data_files("openaudiocopy_optical")

python_license = next(
    path
    for path in (
        Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
        Path(sys.base_prefix) / "LICENSE.txt",
    )
    if path.is_file()
)
datas.append((str(python_license), "openaudiocopy/licenses/python"))

# Executables must be analyzed as binaries, including their shared libraries.
binaries = []
for name, package in (
    ("openaudiocopy-flac", "openaudiocopy_flac"),
    ("openaudiocopy-mp3", "openaudiocopy_mp3"),
    ("openaudiocopy-alac", "openaudiocopy_alac"),
    ("openaudiocopy-opus", "openaudiocopy_opus"),
    ("openaudiocopy-writer", "openaudiocopy_writer"),
):
    directory = Path(distribution(name).locate_file(f"{package}/bin"))
    binaries += [(str(path), f"{package}/bin") for path in directory.iterdir()]

analysis = Analysis(
    [str(root / "scripts/frozen_entry.py")],
    pathex=[str(root / "scripts")],
    binaries=binaries,
    datas=datas,
    hiddenimports=[],
    excludes=["pytest", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets"],
)
# Local installation metadata can contain the developer's checkout path.
analysis.datas = [
    entry
    for entry in analysis.datas
    if not entry[0].replace("\\", "/").endswith(".dist-info/direct_url.json")
]
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="openaudiocopy",
    console=sys.platform == "linux",
    icon=str(root / "assets/branding/openaudiocopy.ico"),
    upx=False,
)
collection = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    name="OpenAudioCopy",
    upx=False,
)

if sys.platform == "darwin":
    with (root / "packaging/macos/Info.plist").open("rb") as stream:
        manifest = plistlib.load(stream)
    manifest["CFBundleShortVersionString"] = project["version"]
    manifest["CFBundleVersion"] = project["version"]
    app = BUNDLE(
        collection,
        name="OpenAudioCopy.app",
        icon=str(root / "assets/branding/openaudiocopy.icns"),
        bundle_identifier=manifest["CFBundleIdentifier"],
        info_plist=manifest,
    )
