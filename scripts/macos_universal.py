"""Fuse an arm64 and an x86_64 macOS app bundle into one universal bundle.

PyInstaller builds a bundle for the architecture it runs on, and not every
wheel ships universal binaries. Each architecture is therefore frozen on its
own runner, and the two bundles are joined file by file:

- identical files and symbolic links are copied once;
- a Mach-O file that differs becomes one universal file through `lipo`; a
  file that already holds both architectures is taken as it is;
- any other file that differs, such as an archive of bytecode compiled at a
  different moment, is taken from the arm64 bundle and reported, so the build
  log names every file whose two copies disagreed.

The fused bundle is signed again ad hoc, as `lipo` invalidates signatures.
"""

import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

# Mach-O magic numbers: thin 32/64-bit in both byte orders, and universal.
THIN_MAGIC = {
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
}
UNIVERSAL_MAGIC = b"\xca\xfe\xba\xbe"
ARCHITECTURES = {"arm64", "x86_64"}

Run = Callable[[list[str]], str]


@dataclass(slots=True)
class FuseReport:
    """Files the two bundles did not share as identical or fusable copies."""

    one_sided: list[str] = field(default_factory=list)
    differing: list[str] = field(default_factory=list)


def _run(command: list[str]) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def is_mach_o(path: Path) -> bool:
    with path.open("rb") as stream:
        magic = stream.read(4)
    return magic in THIN_MAGIC or magic == UNIVERSAL_MAGIC


def is_universal(path: Path, run: Run) -> bool:
    with path.open("rb") as stream:
        if stream.read(4) != UNIVERSAL_MAGIC:
            return False
    return set(run(["lipo", "-archs", str(path)]).split()) >= ARCHITECTURES


def fuse(arm: Path, intel: Path, output: Path, run: Run = _run) -> FuseReport:
    """Write the universal bundle and report what was not a clean merge."""
    if output.exists():
        shutil.rmtree(output)
    report = FuseReport()

    for directory, folders, files in os.walk(arm, followlinks=False):
        relative = Path(directory).relative_to(arm)
        (output / relative).mkdir(parents=True, exist_ok=True)
        for name in sorted(folders + files):
            source = Path(directory) / name
            if source.is_dir() and not source.is_symlink():
                continue
            _fuse_entry(relative / name, arm, intel, output, run, report)

    # Whatever only the x86_64 bundle holds is copied as it is.
    for directory, folders, files in os.walk(intel, followlinks=False):
        relative = Path(directory).relative_to(intel)
        for name in sorted(folders + files):
            target = output / relative / name
            if target.exists() or target.is_symlink():
                continue
            source = Path(directory) / name
            report.one_sided.append(str(relative / name))
            if source.is_dir() and not source.is_symlink():
                target.mkdir(parents=True)
            else:
                shutil.copy2(source, target, follow_symlinks=False)
    return report


def _fuse_entry(
    relative: Path,
    arm: Path,
    intel: Path,
    output: Path,
    run: Run,
    report: FuseReport,
) -> None:
    first, second, target = arm / relative, intel / relative, output / relative
    if first.is_symlink():
        if second.is_symlink() and os.readlink(second) != os.readlink(first):
            report.differing.append(str(relative))
        target.symlink_to(os.readlink(first))
        return
    if not second.exists():
        report.one_sided.append(str(relative))
        shutil.copy2(first, target)
        return
    if first.read_bytes() == second.read_bytes():
        shutil.copy2(first, target)
        return
    if not (is_mach_o(first) and is_mach_o(second)):
        report.differing.append(str(relative))
        shutil.copy2(first, target)
        return

    if is_universal(first, run):
        shutil.copy2(first, target)
    elif is_universal(second, run):
        shutil.copy2(second, target)
    else:
        run(["lipo", "-create", str(first), str(second), "-output", str(target)])
        shutil.copystat(first, target)


def sign(bundle: Path, run: Run = _run) -> None:
    """Sign the fused bundle ad hoc and check the signature."""
    run(["codesign", "--force", "--deep", "--sign", "-", str(bundle)])
    run(["codesign", "--verify", "--deep", "--strict", str(bundle)])
