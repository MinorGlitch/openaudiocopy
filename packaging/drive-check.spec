"""Drive Check bundle; run through scripts/build_installers.py --product drive-check.

It carries the same libraries, native code and data as the application, so
the tests run what OpenAudioCopy runs.
"""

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
    [str(root / "scripts/frozen_drive_check.py")],
    pathex=[str(root / "scripts")],
    binaries=program_binaries(),
    datas=data_files(("openaudiocopy", "openaudiocopy-drive-check")),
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
    name="openaudiocopy-drive-check",
    console=sys.platform == "linux",
    icon=str(root / "assets/branding/openaudiocopy.ico"),
    upx=False,
)
collection = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    name="OpenAudioCopyDriveCheck",
    upx=False,
)

if sys.platform == "darwin":
    with (root / "packaging/macos/Info.plist").open("rb") as stream:
        manifest = plistlib.load(stream)
    manifest.update(
        CFBundleDisplayName="OpenAudioCopy Drive Check",
        CFBundleName="Drive Check",
        CFBundleIdentifier=manifest["CFBundleIdentifier"] + ".DriveCheck",
        CFBundleExecutable="openaudiocopy-drive-check",
        CFBundleShortVersionString=apple_version(project["version"]),
        CFBundleVersion=apple_version(project["version"]),
    )
    manifest.pop("NSMicrophoneUsageDescription", None)
    app = BUNDLE(
        collection,
        name="OpenAudioCopy Drive Check.app",
        icon=str(root / "assets/branding/openaudiocopy.icns"),
        bundle_identifier=manifest["CFBundleIdentifier"],
        info_plist=manifest,
    )
