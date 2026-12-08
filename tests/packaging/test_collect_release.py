"""One release folder from the Installers jobs' packages and records."""

import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/collect_release.py"
PLATFORMS = (
    ("linux", "x86_64", "AppImage"),
    ("linux", "aarch64", "AppImage"),
    ("windows", "x86_64", "exe"),
    ("windows", "arm64", "exe"),
    ("macos", "universal", "dmg"),
)
PRODUCTS = (("app", "OpenAudioCopy"), ("drive-check", "OpenAudioCopy-DriveCheck"))
# Each program's build on each platform: (product, prefix, system, machine, files).
BUILDS = tuple(
    (product, prefix, system, machine, (f"{prefix}-0.1.0b1-{system}-{machine}.{kind}",))
    for product, prefix in PRODUCTS
    for system, machine, kind in PLATFORMS
)


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("collect_release", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def artifact(
    root: Path,
    product: str,
    prefix: str,
    system: str,
    machine: str,
    installers: tuple[str, ...],
    *,
    version: str = "0.1.0b1",
) -> Path:
    """One program's upload: its packages, checksum list and build record."""
    folder = root / f"{prefix}-{system}-{machine}"
    folder.mkdir(parents=True)
    stem = f"{prefix}-{version}-{system}-{machine}"
    checksums = []
    for name in installers:
        data = f"{name} contents".encode()
        (folder / name).write_bytes(data)
        checksums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    (folder / f"{stem}-SHA256SUMS.txt").write_text("".join(checksums))
    (folder / f"{stem}-build.json").write_text(
        json.dumps(
            {
                "product": product,
                "version": version,
                "platform": system,
                "architecture": machine,
                "installers": list(installers),
            }
        )
    )
    return folder


def upload(root: Path, builds: tuple = BUILDS) -> list[Path]:
    return [artifact(root, *build) for build in builds]


def test_every_package_is_collected_with_one_checksum_list(tmp_path: Path) -> None:
    collect = load()
    upload(tmp_path / "artifacts")

    packages = collect.collect(tmp_path / "artifacts", tmp_path / "release", "v0.1.0b1")

    names = sorted(name for *_build, installers in BUILDS for name in installers)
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
    upload(tmp_path / "artifacts")

    with pytest.raises(collect.ReleaseError, match="tag is v0.1.0b2"):
        collect.collect(tmp_path / "artifacts", tmp_path / "release", "v0.1.0b2")


def test_a_release_without_a_program_on_every_platform_is_refused(
    tmp_path: Path,
) -> None:
    collect = load()
    upload(tmp_path / "artifacts", BUILDS[:-1])

    with pytest.raises(
        collect.ReleaseError, match="No build for drive-check macos universal"
    ):
        collect.collect(tmp_path / "artifacts", tmp_path / "release", "v0.1.0b1")


def test_a_package_that_differs_from_its_checksum_is_refused(tmp_path: Path) -> None:
    collect = load()
    folders = upload(tmp_path / "artifacts")
    (folders[0] / BUILDS[0][4][0]).write_bytes(b"changed after the build")

    with pytest.raises(collect.ReleaseError, match="does not match"):
        collect.collect(tmp_path / "artifacts", tmp_path / "release", "v0.1.0b1")


@pytest.mark.parametrize(
    ("tag", "expected"),
    [("v0.1.0b1", True), ("v1.0.0rc2", True), ("v0.2.0a1", True), ("v1.0.0", False)],
)
def test_only_final_versions_are_full_releases(tag: str, expected: bool) -> None:
    assert load().prerelease(tag) is expected
