"""A foreign restore path must survive rollback refusal and later recovery."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.replacement import (
    Replacement,
    ReplacementJournal,
    RollbackError,
    file_sha256,
)

from .test_replacement_restart import CHILD


@pytest.mark.parametrize("operation", ["finish", "discard"])
@pytest.mark.parametrize("foreign", ["copy", "hardlink", "symlink", "dangling"])
def test_rollback_refuses_foreign_restore_path_and_remains_recoverable(
    tmp_path: Path, operation: str, foreign: str
) -> None:
    database = tmp_path / "queue.sqlite3"
    staging = tmp_path / ".repair-stage"
    staging.mkdir()
    items = []
    for index in range(2):
        destination = tmp_path / f"track-{index}.flac"
        destination.write_bytes(f"original {index}".encode())
        source = staging / destination.name
        source.write_bytes(f"repaired {index}".encode())
        items.append(
            Replacement(
                source, destination, file_sha256(destination, CancellationToken())
            )
        )

    store = JobStore(database)
    try:
        ReplacementJournal(store).register("repair", tuple(items), staging)
    finally:
        store.close()
    crashed = subprocess.run([sys.executable, "-c", CHILD, str(database)], timeout=20)
    assert crashed.returncode == 73
    assert items[0].destination.read_bytes() == b"repaired 0"

    restore = staging / "rollback" / "0.restore"
    unrelated = tmp_path / "unrelated.bin"
    # Identical bytes do not establish ownership of a distinct inode or symlink.
    unrelated.write_bytes(b"original 0")
    if foreign == "copy":
        restore.write_bytes(unrelated.read_bytes())
    elif foreign == "hardlink":
        os.link(unrelated, restore)
    else:
        if foreign == "dangling":
            unrelated.unlink()
        restore.symlink_to(unrelated)
    restore_identity = restore.lstat()

    original_second = tmp_path / "second-original"
    if operation == "finish":
        items[1].destination.rename(original_second)
        items[1].destination.write_bytes(b"Unrelated final output")

    for _ in range(2):
        store = JobStore(database)
        try:
            before = store.publication("replace:repair")
            journal = ReplacementJournal(store)
            with pytest.raises(RollbackError if operation == "finish" else ValueError):
                if operation == "finish":
                    journal.finish("repair", CancellationToken())
                else:
                    journal.discard("repair")
            assert store.publication("replace:repair") == before
            assert items[0].destination.read_bytes() == b"repaired 0"
            assert items[1].destination.read_bytes() == (
                b"Unrelated final output" if operation == "finish" else b"original 1"
            )
            # Reading the unrelated hardlink below can update this inode's atime.
            # Ownership and modification fields must still remain unchanged.
            actual = restore.lstat()
            for field in (
                "st_dev",
                "st_ino",
                "st_mode",
                "st_nlink",
                "st_size",
                "st_mtime_ns",
                "st_ctime_ns",
            ):
                assert getattr(actual, field) == getattr(restore_identity, field)
            if foreign == "dangling":
                assert not unrelated.exists()
            else:
                assert unrelated.read_bytes() == b"original 0"
        finally:
            store.close()

    restore.unlink()
    store = JobStore(database)
    try:
        journal = ReplacementJournal(store)
        if operation == "finish":
            with pytest.raises(ValueError, match="changed before replacement"):
                journal.finish("repair", CancellationToken())
            assert items[0].destination.read_bytes() == b"original 0"
            items[1].destination.unlink()
            original_second.rename(items[1].destination)
            journal.finish("repair", CancellationToken())
            expected = (b"repaired 0", b"repaired 1")
        else:
            journal.discard("repair")
            expected = (b"original 0", b"original 1")
        assert tuple(item.destination.read_bytes() for item in items) == expected
    finally:
        store.close()
