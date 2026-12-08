"""Native application bundle; run through scripts/build_installers.py."""

import os
import plistlib
import sys
import tomllib
from pathlib import Path

root = Path(SPECPATH).parent
sys.path.insert(0, str(root / "packaging"))
sys.path.insert(0, str(root / "scripts"))
from build_installers import apple_version  # noqa: E402
from bundle_parts import (  # noqa: E402
    HOOKS,
    KEPT_SYSTEM_LIBRARIES,
    SYSTEM_LIBRARIES,
    data_files,
    program_binaries,
    without_install_paths,
)

project = tomllib.loads((root / "pyproject.toml").read_text())["project"]

analysis = Analysis(
    [str(root / "scripts/frozen_entry.py")],
    pathex=[str(root / "scripts")],
    binaries=program_binaries(),
    datas=data_files(("openaudiocopy",)),
    hiddenimports=[],
    hookspath=[str(HOOKS)],
)
analysis.datas = without_install_paths(analysis.datas)
if os.environ.get(SYSTEM_LIBRARIES) == "1":
    analysis.exclude_system_libraries(list_of_exceptions=KEPT_SYSTEM_LIBRARIES)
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
    manifest["CFBundleShortVersionString"] = apple_version(project["version"])
    manifest["CFBundleVersion"] = apple_version(project["version"])
    app = BUNDLE(
        collection,
        name="OpenAudioCopy.app",
        icon=str(root / "assets/branding/openaudiocopy.icns"),
        bundle_identifier=manifest["CFBundleIdentifier"],
        info_plist=manifest,
    )
