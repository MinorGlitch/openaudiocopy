"""One release folder from the Installers jobs' packages and records."""

import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/collect_release.py"
BUILDS = (
    ("linux", "x86_64", ("OpenAudioCopy-0.1.0b1-linux-x86_64.AppImage",)),
    ("linux", "aarch64", ("OpenAudioCopy-0.1.0b1-linux-aarch64.AppImage",)),
    ("windows", "x86_64", ("OpenAudioCopy-0.1.0b1-windows-x86_64.exe",)),
    ("windows", "arm64", ("OpenAudioCopy-0.1.0b1-windows-arm64.exe",)),
    ("macos", "universal", ("OpenAudioCopy-0.1.0b1-macos-universal.dmg",)),
)


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("collect_release", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def artifact(
    root: Path,
    system: str,
    machine: str,
    installers: tuple[str, ...],
    *,
    version: str = "0.1.0b1",
) -> Path:
    """One job's upload: its packages, checksum list and build record."""
    folder = root / f"OpenAudioCopy-{system}-{machine}"
    folder.mkdir(parents=True)
    stem = f"OpenAudioCopy-{version}-{system}-{machine}"
    checksums = []
    for name in installers:
        data = f"{name} contents".encode()
        (folder / name).write_bytes(data)
        checksums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    (folder / f"{stem}-SHA256SUMS.txt").write_text("".join(checksums))
    (folder / f"{stem}-build.json").write_text(
        json.dumps(
            {
                "version": version,
                "platform": system,
                "architecture": machine,
                "installers": list(installers),
            }
        )
    )
    return folder


def test_every_package_is_collected_with_one_checksum_list(tmp_path: Path) -> None:
    collect = load()
    for system, machine, installers in BUILDS:
        artifact(tmp_path / "artifacts", system, machine, installers)
    # The per-architecture macOS bundles are fused later and are not released.
    (tmp_path / "artifacts/macos-frozen-arm64").mkdir()
    (tmp_path / "artifacts/macos-frozen-arm64/frozen.tar.gz").write_bytes(b"bundles")

    packages = collect.collect(tmp_path / "artifacts", tmp_path / "release", "v0.1.0b1")

    names = sorted(
        name for _system, _machine, installers in BUILDS for name in installers
    )
    assert [path.name for path in packages] == names
    released = sorted(path.name for path in (tmp_path / "release").iterdir())
    assert released == sorted([*names, "SHA256SUMS.txt"])
    lines = (tmp_path / "release/SHA256SUMS.txt").read_text().splitlines()
    assert [line.split("  ")[1] for line in lines] == names
    for line in lines:
        value, name = line.split("  ")
        data = (tmp_path / "release" / name).read_bytes()
        assert value == hashlib.sha256(data).hexdigest()


def test_a_tag_for_another_version_is_refused(tmp_path: Path) -> None:
    collect = load()
    for system, machine, installers in BUILDS:
        artifact(tmp_path / "artifacts", system, machine, installers)

    with pytest.raises(collect.ReleaseError, match="tag is v0.1.0b2"):
        collect.collect(tmp_path / "artifacts", tmp_path / "release", "v0.1.0b2")


def test_a_release_without_every_platform_is_refused(tmp_path: Path) -> None:
    collect = load()
    for system, machine, installers in BUILDS[:-1]:
        artifact(tmp_path / "artifacts", system, machine, installers)

    with pytest.raises(collect.ReleaseError, match="No build for macos universal"):
        collect.collect(tmp_path / "artifacts", tmp_path / "release", "v0.1.0b1")


def test_a_package_that_differs_from_its_checksum_is_refused(tmp_path: Path) -> None:
    collect = load()
    folders = [
        artifact(tmp_path / "artifacts", system, machine, installers)
        for system, machine, installers in BUILDS
    ]
    (folders[0] / BUILDS[0][2][0]).write_bytes(b"changed after the build")

    with pytest.raises(collect.ReleaseError, match="does not match"):
        collect.collect(tmp_path / "artifacts", tmp_path / "release", "v0.1.0b1")


@pytest.mark.parametrize(
    ("tag", "expected"),
    [("v0.1.0b1", True), ("v1.0.0rc2", True), ("v0.2.0a1", True), ("v1.0.0", False)],
)
def test_only_final_versions_are_full_releases(tag: str, expected: bool) -> None:
    assert load().prerelease(tag) is expected
