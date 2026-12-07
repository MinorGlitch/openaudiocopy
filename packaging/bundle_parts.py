"""What every packaged program carries: OpenAudioCopy's data, encoders and helpers.

The application's spec and Drive Check's spec both use this, so the two
bundles hold the same libraries, native code and data.
"""

import sys
import sysconfig
from importlib.metadata import distribution
from importlib.util import find_spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

DATA_PACKAGES = (
    "openaudiocopy",
    "openaudiocopy_kernels",
    "openaudiocopy_flac",
    "openaudiocopy_mp3",
    "openaudiocopy_alac",
    "openaudiocopy_opus",
    "openaudiocopy_writer",
    "sqlce",
)
# Encoder and writer programs, analysed as binaries with their libraries.
PROGRAMS = (
    ("openaudiocopy-flac", "openaudiocopy_flac"),
    ("openaudiocopy-mp3", "openaudiocopy_mp3"),
    ("openaudiocopy-alac", "openaudiocopy_alac"),
    ("openaudiocopy-opus", "openaudiocopy_opus"),
    ("openaudiocopy-writer", "openaudiocopy_writer"),
)
# pkexec runs this script as root on Linux; a packaged program runs it from
# the bundle as a plain file (see scripts/frozen_vendor_helper.py).
VENDOR_HELPER = Path("openaudiocopy/devices/hardware/linux/vendor_helper.py")
# The build day, which scripts/build_installers.py writes before freezing;
# openaudiocopy.release reads it for the title bar.
BUILD_INFO = Path(__file__).resolve().parents[1] / "build/installers/build-info.json"
EXCLUDES = ["pytest", "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets"]


def data_files(metadata: tuple[str, ...]) -> list[tuple[str, str]]:
    datas = []
    for name in metadata:
        datas += copy_metadata(name, recursive=True)
    for package in DATA_PACKAGES:
        datas += collect_data_files(package, excludes=["bin/*"])
    if sys.platform == "darwin":
        datas += collect_data_files("openaudiocopy_optical")

    spec = find_spec("openaudiocopy")
    assert spec is not None and spec.origin is not None
    helper = Path(spec.origin).parent.parent / VENDOR_HELPER
    datas.append((str(helper), str(VENDOR_HELPER.parent)))
    if not BUILD_INFO.is_file():
        raise SystemExit("Build through scripts/build_installers.py")
    datas.append((str(BUILD_INFO), "openaudiocopy"))

    python_license = next(
        path
        for path in (
            Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
            Path(sys.base_prefix) / "LICENSE.txt",
        )
        if path.is_file()
    )
    datas.append((str(python_license), "openaudiocopy/licenses/python"))
    return datas


def program_binaries() -> list[tuple[str, str]]:
    binaries = []
    for name, package in PROGRAMS:
        directory = Path(distribution(name).locate_file(f"{package}/bin"))
        binaries += [(str(path), f"{package}/bin") for path in directory.iterdir()]
    return binaries


def without_install_paths(datas: list[tuple]) -> list[tuple]:
    """Leave out installation records, which can hold the build checkout's path."""
    return [
        entry
        for entry in datas
        if not entry[0].replace("\\", "/").endswith(".dist-info/direct_url.json")
    ]
