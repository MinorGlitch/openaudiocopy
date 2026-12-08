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
# The Linux tar.gz uses the distribution's own libraries; build_installers.py
# sets this when it freezes the programs for it. These system libraries stay in
# that package too: Qt's X11 platform plugin needs them, and many distributions
# do not install them with the desktop.
SYSTEM_LIBRARIES = "OPENAUDIOCOPY_SYSTEM_LIBRARIES"
KEPT_SYSTEM_LIBRARIES = [
    "libxcb-cursor.so*",
    "libxcb-icccm.so*",
    "libxcb-image.so*",
    "libxcb-keysyms.so*",
    "libxcb-render-util.so*",
    "libxcb-util.so*",
    "libxkbcommon-x11.so*",
]
# The project's PyInstaller hooks, which replace PyInstaller's own for the
# PySide6 modules whose plugins or translations the programs do not use.
HOOKS = Path(__file__).resolve().parent / "hooks"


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


def qt_module(
    module: str,
    *,
    unused_plugins: tuple[str, ...] = (),
    translations: bool = True,
) -> tuple[list, list, list]:
    """PyInstaller's collection for a PySide6 module, less what the programs skip.

    `unused_plugins` names plugin folders, such as "tls", or single plugins,
    such as "platformthemes/qgtk3". A plugin that is not collected brings none
    of the libraries it links to.
    """
    from PyInstaller.utils.hooks.qt import get_qt_library_info

    library = get_qt_library_info("PySide6")
    hiddenimports, binaries, datas = library.collect_module(module)
    plugins = Path(library.qt_rel_dir, "plugins")

    def unused(source: str, destination: str) -> bool:
        folder = Path(destination)
        if not folder.is_relative_to(plugins):
            return False
        kind = folder.relative_to(plugins).as_posix()
        name = Path(source).name.removeprefix("lib").split(".")[0]
        return kind in unused_plugins or f"{kind}/{name}" in unused_plugins

    binaries = [entry for entry in binaries if not unused(*entry)]
    if not translations:
        datas = [entry for entry in datas if Path(entry[1]).name != "translations"]
    return hiddenimports, binaries, datas


def without_install_paths(datas: list[tuple]) -> list[tuple]:
    """Leave out installation records, which can hold the build checkout's path."""
    return [
        entry
        for entry in datas
        if not entry[0].replace("\\", "/").endswith(".dist-info/direct_url.json")
    ]
