"""Commit related native settings files together, restoring them on failure."""

import logging
import os
import shutil
import tempfile
from pathlib import Path


def _temporary(destination: Path, data: bytes) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".settings-", dir=destination.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def save_group(files: tuple[tuple[Path, bytes], ...]) -> None:
    if len({path for path, _ in files}) != len(files):
        raise ValueError("Settings commit contains duplicate destinations")

    staged: dict[Path, Path] = {}
    originals: dict[Path, Path] = {}
    committed: list[Path] = []
    retained: set[Path] = set()
    try:
        for path, data in files:
            staged[path] = _temporary(path, data)
            if path.exists() or path.is_symlink():
                # Settings files are small; a copy keeps the original on any
                # filesystem while the new file takes its name.
                original = _temporary(path, b"")
                original.unlink()
                try:
                    shutil.copyfile(path, original, follow_symlinks=False)
                    shutil.copystat(path, original, follow_symlinks=False)
                except BaseException:
                    original.unlink(missing_ok=True)
                    raise
                originals[path] = original

        for path, _ in files:
            os.replace(staged[path], path)
            committed.append(path)
    except BaseException as error:
        failures = []
        for path in reversed(committed):
            try:
                original = originals.get(path)
                if original is None:
                    path.unlink()
                else:
                    os.replace(original, path)
            except OSError as rollback_error:
                if path in originals:
                    retained.add(originals[path])
                failures.append(f"{path}: {rollback_error}")
        if failures:
            raise OSError(
                "Could not restore settings; original files retained at "
                + ", ".join(str(path) for path in retained)
                + ": "
                + "; ".join(failures)
            ) from error
        raise
    finally:
        for temporary in (*staged.values(), *originals.values()):
            if temporary not in retained:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    # Cleanup cannot turn an already committed update into an
                    # unsaved dialog or mask the original rollback failure.
                    logging.getLogger(__name__).warning(
                        "Could not remove temporary settings file %s",
                        temporary,
                        exc_info=True,
                    )
