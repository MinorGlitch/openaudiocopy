"""Gather the packages of every Installers build into one release folder.

Each program's build leaves a `*-build.json` record and a checksum list beside its
packages. This copies the packages listed in those records into one folder,
checks each against its job's checksum, and writes one SHA256SUMS.txt for the
release. It refuses a tag that names another version than the builds carry,
and a release that lacks either program on one of the platforms.

    python scripts/collect_release.py ARTIFACTS RELEASE --tag v0.1.0b1

Only the standard library is used, so the release job needs no environment.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

# Every release carries both programs, each built for these platforms.
PRODUCTS = ("app", "drive-check")
PLATFORMS = {
    ("linux", "x86_64"),
    ("linux", "aarch64"),
    ("windows", "x86_64"),
    ("windows", "arm64"),
    ("macos", "universal"),
}


class ReleaseError(Exception):
    pass


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def job_checksums(record: Path) -> dict[str, str]:
    """The checksums the build job wrote beside its record."""
    listing = record.with_name(
        record.name.removesuffix("-build.json") + "-SHA256SUMS.txt"
    )
    checksums = {}
    for line in listing.read_text(encoding="utf-8").splitlines():
        value, name = line.split(maxsplit=1)
        checksums[name.strip()] = value
    return checksums


def collect(artifacts: Path, release: Path, tag: str) -> list[Path]:
    """Copy every listed package into `release` and return them in name order."""
    records = sorted(artifacts.rglob("*-build.json"))
    if not records:
        raise ReleaseError(f"No build records under {artifacts}")

    release.mkdir(parents=True, exist_ok=True)
    built = set()
    packages: dict[str, Path] = {}
    for record in records:
        build = json.loads(record.read_text(encoding="utf-8"))
        if f"v{build['version']}" != tag:
            raise ReleaseError(
                f"{record.name} is version {build['version']}, but the tag is {tag}"
            )
        built.add((build["product"], build["platform"], build["architecture"]))

        checksums = job_checksums(record)
        for name in build["installers"]:
            source = record.with_name(name)
            if name in packages:
                raise ReleaseError(f"Two builds produced {name}")
            if checksums.get(name) != digest(source):
                raise ReleaseError(f"{name} does not match its build's checksum")
            target = release / name
            shutil.copy2(source, target)
            packages[name] = target

    expected = {(product, *build) for product in PRODUCTS for build in PLATFORMS}
    missing = expected - built
    if missing:
        names = ", ".join(" ".join(build) for build in sorted(missing))
        raise ReleaseError(f"No build for {names}")

    ordered = [packages[name] for name in sorted(packages)]
    (release / "SHA256SUMS.txt").write_text(
        "".join(f"{digest(path)}  {path.name}\n" for path in ordered),
        encoding="utf-8",
    )
    return ordered


def prerelease(tag: str) -> bool:
    """Alphas, betas and release candidates are published as pre-releases."""
    return re.fullmatch(r"v\d+(\.\d+)*", tag) is None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", type=Path, help="the downloaded build artifacts")
    parser.add_argument("release", type=Path, help="the folder to fill")
    parser.add_argument("--tag", required=True, help="the release tag, such as v0.1.0")
    arguments = parser.parse_args()

    try:
        packages = collect(arguments.artifacts, arguments.release, arguments.tag)
    except ReleaseError as error:
        raise SystemExit(f"Cannot collect the release: {error}") from None
    for package in packages:
        print(package.name)

    # In GitHub Actions, later steps read whether to mark a pre-release.
    outputs = os.environ.get("GITHUB_OUTPUT")
    if outputs:
        with open(outputs, "a", encoding="utf-8") as stream:
            stream.write(f"prerelease={str(prerelease(arguments.tag)).lower()}\n")


if __name__ == "__main__":
    main()
