"""Fusing two macOS bundles, with `lipo` replaced by a recorder."""

import importlib.util
import os
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/macos_universal.py"
THIN_ARM = b"\xcf\xfa\xed\xfe" + b"arm64"
THIN_INTEL = b"\xcf\xfa\xed\xfe" + b"x86_64"
FAT = b"\xca\xfe\xba\xbe" + b"both"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("macos_universal", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Lipo:
    """Answers `lipo -archs` and writes a marker file for `lipo -create`."""

    def __init__(self) -> None:
        self.created: list[list[str]] = []

    def __call__(self, command: list[str]) -> str:
        if command[1] == "-archs":
            return "x86_64 arm64\n"
        self.created.append(command)
        Path(command[-1]).write_bytes(FAT)
        return ""


def bundle(root: Path, binary: bytes, resource: bytes) -> Path:
    contents = root / "App.app/Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Frameworks").mkdir()
    (contents / "MacOS/app").write_bytes(binary)
    (contents / "Frameworks/shared.dylib").write_bytes(FAT)
    (contents / "Resources").mkdir()
    (contents / "Resources/base_library.zip").write_bytes(resource)
    (contents / "Info.plist").write_bytes(b"<plist/>")
    (contents / "Resources/link").symlink_to("../Info.plist")
    return root / "App.app"


@pytest.mark.skipif(os.name == "nt", reason="bundles hold symbolic links")
def test_differing_binaries_are_joined_and_shared_files_copied(
    tmp_path: Path,
) -> None:
    universal = load()
    arm = bundle(tmp_path / "arm", THIN_ARM, b"compiled on arm64")
    intel = bundle(tmp_path / "intel", THIN_INTEL, b"compiled on x86_64")
    (intel / "Contents/Frameworks/intel-only.dylib").write_bytes(THIN_INTEL)
    lipo = Lipo()

    output = tmp_path / "App.app"
    report = universal.fuse(arm, intel, output, run=lipo)

    # Only the thin program needed lipo; the universal library was copied.
    (create,) = lipo.created
    assert create[:2] == ["lipo", "-create"]
    assert (output / "Contents/MacOS/app").read_bytes() == FAT
    assert (output / "Contents/Frameworks/shared.dylib").read_bytes() == FAT
    assert os.readlink(output / "Contents/Resources/link") == "../Info.plist"
    assert report.one_sided == ["Contents/Frameworks/intel-only.dylib"]
    assert report.differing == ["Contents/Resources/base_library.zip"]
    resource = output / "Contents/Resources/base_library.zip"
    assert resource.read_bytes() == b"compiled on arm64"
