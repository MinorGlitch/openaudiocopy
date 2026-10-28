"""Ownership and recoverable cleanup of shared working PCM, never final outputs."""

import json
import os
import shutil
from pathlib import Path
from threading import RLock

from .model import OutputLocation
from .store import JobStore


def file_identity(path: Path) -> list[int]:
    stat = path.stat(follow_symlinks=False)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected an ordinary owned file: {path}")
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]


def sync_file(path: Path) -> None:
    # Windows flushes require write access, even after the writer has closed.
    with path.open("r+b") as stream:
        os.fsync(stream.fileno())


def sync_directory(path: Path) -> None:
    if os.name != "nt":
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class Artifacts:
    def __init__(self, store: JobStore) -> None:
        self.store = store
        self._cleanup_lock = RLock()

    def reserve(self, path: Path, batch_id: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb"):
            pass
        self.store.save_source(
            path, batch_id, json.dumps(file_identity(path)), sealed=False
        )
        return path

    def seal(self, path: Path, batch_id: str | None) -> None:
        existing = self.store.source(path)
        identity = file_identity(path)
        if existing and json.loads(existing["identity"])[:2] != identity[:2]:
            raise ValueError("Working PCM was replaced before it could be sealed")
        sync_file(path)
        sync_directory(path.parent)
        self.store.save_source(path, batch_id, json.dumps(identity), sealed=True)

    def discard(self, path: Path, *, deliberate: bool = False) -> None:
        with self._cleanup_lock:
            self.validate_discard(path, deliberate=deliberate)
            if self.store.source(path) is None:
                return
            self.store.cleanup_source(path)
            if path.exists() or path.is_symlink():
                path.unlink()
                sync_directory(path.parent)
            self.store.cleanup_source(path, finished=True)

    def validate_discard(self, path: Path, *, deliberate: bool = False) -> None:
        """Check ownership without changing files or cleanup state."""
        with self._cleanup_lock:
            self._validate_discard(path, deliberate=deliberate)

    def _validate_discard(self, path: Path, *, deliberate: bool) -> None:
        row = self.store.source(path)
        if row is None:
            return
        # An unavailable volume must not be mistaken for completed deletion.
        if not path.parent.is_dir():
            raise FileNotFoundError(
                f"Working audio volume is unavailable: {path.parent}"
            )
        if path.exists() or path.is_symlink():
            expected = json.loads(row["identity"])
            actual = file_identity(path)
            # An unfinished file may change length, but not ownership.
            if actual[:2] != expected[:2] or (
                row["sealed"] and not deliberate and actual != expected
            ):
                raise ValueError("Working PCM was replaced; it will not be deleted")


def output_location(destination: Path) -> OutputLocation:
    path = destination.parent
    while not path.exists() and path.parent != path:
        path = path.parent
    stat = path.stat()
    return OutputLocation(path.absolute(), stat.st_dev, stat.st_ino)


def check_location(location: OutputLocation | None) -> None:
    if location is None:
        raise ValueError("Output location was not registered")
    stat = location.path.stat()
    if (stat.st_dev, stat.st_ino) != (location.device, location.inode):
        raise FileNotFoundError(f"Output volume or directory changed: {location.path}")


def check_workspace(location: OutputLocation | None) -> None:
    if location is None:
        return
    if location.path.exists() or location.path.is_symlink():
        if location.path.is_symlink():
            raise ValueError("Owned working directory was replaced")
        try:
            check_location(location)
        except FileNotFoundError as error:
            raise ValueError("Owned working directory was replaced") from error
    elif not location.path.parent.is_dir():
        raise FileNotFoundError("Working volume is unavailable")


def discard_workspace(location: OutputLocation | None) -> None:
    check_workspace(location)
    if location is not None and location.path.exists():
        shutil.rmtree(location.path)
        sync_directory(location.path.parent)
