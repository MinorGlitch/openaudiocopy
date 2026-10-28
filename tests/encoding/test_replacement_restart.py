"""A repair commit can reconcile a process exit between file replacements."""

import subprocess
import sys
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.replacement import ReplacementJournal
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.replacement import Replacement, file_sha256

CHILD = """
import os, sys
from pathlib import Path
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.encoding.replacement import ReplacementJournal
store = JobStore(Path(sys.argv[1]))
original = os.replace
def interrupted(source, destination):
    original(source, destination)
    os._exit(73)
os.replace = interrupted
ReplacementJournal(store).finish("repair", CancellationToken())
"""

ROLLBACK_CHILD = """
import os, sys
from pathlib import Path
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.encoding.replacement import ReplacementJournal
store = JobStore(Path(sys.argv[1]))
operation, checkpoint = sys.argv[2:]
original_link, original_replace = os.link, os.replace
def link(source, destination):
    original_link(source, destination)
    if Path(destination).suffix == ".restore" and checkpoint == "linked":
        os._exit(74)
def replace(source, destination):
    original_replace(source, destination)
    if Path(source).suffix == ".restore" and checkpoint == "restored":
        os._exit(74)
os.link, os.replace = link, replace
journal = ReplacementJournal(store)
if operation == "finish":
    journal.finish("repair", CancellationToken())
else:
    journal.discard("repair")
"""


@pytest.mark.parametrize("changed", [False, True])
def test_replacement_commit_resumes_or_rolls_back_owned_files(
    tmp_path: Path, changed: bool
) -> None:
    database = tmp_path / "jobs.sqlite3"
    staging = tmp_path / ".repair-stage-test"
    staging.mkdir()
    items = []
    for index in range(3):
        destination = tmp_path / f"output{index}.flac"
        destination.write_bytes(f"original {index}".encode())
        staged = staging / f"replacement{index}.flac"
        staged.write_bytes(f"replacement {index}".encode())
        items.append(
            Replacement(
                staged, destination, file_sha256(destination, CancellationToken())
            )
        )
    store = JobStore(database)
    ReplacementJournal(store).register("repair", tuple(items), staging)
    store.close()
    result = subprocess.run([sys.executable, "-c", CHILD, str(database)], timeout=20)
    assert result.returncode == 73
    assert items[0].destination.read_bytes() == b"replacement 0"
    if changed:
        items[1].destination.write_bytes(b"Unrelated edit")
    store = JobStore(database)
    try:
        journal = ReplacementJournal(store)
        if changed:
            with pytest.raises(ValueError, match="changed before replacement"):
                journal.finish("repair", CancellationToken())
            assert items[0].destination.read_bytes() == b"original 0"
            assert items[1].destination.read_bytes() == b"Unrelated edit"
        else:
            journal.finish("repair", CancellationToken())
            assert [item.destination.read_bytes() for item in items] == [
                f"replacement {i}".encode() for i in range(3)
            ]
            journal.finish("repair", CancellationToken())
    finally:
        store.close()


@pytest.mark.parametrize("operation", ["finish", "discard"])
@pytest.mark.parametrize("checkpoint", ["linked", "restored"])
def test_rollback_resumes_after_termination(
    tmp_path: Path, operation: str, checkpoint: str
) -> None:
    database = tmp_path / "jobs.sqlite3"
    staging = tmp_path / ".repair-stage-test"
    staging.mkdir()
    items = []
    for index in range(2):
        destination = tmp_path / f"output{index}.flac"
        destination.write_bytes(f"original {index}".encode())
        staged = staging / f"replacement{index}.flac"
        staged.write_bytes(f"replacement {index}".encode())
        items.append(
            Replacement(
                staged, destination, file_sha256(destination, CancellationToken())
            )
        )
    store = JobStore(database)
    ReplacementJournal(store).register("repair", tuple(items), staging)
    store.close()
    result = subprocess.run([sys.executable, "-c", CHILD, str(database)], timeout=20)
    assert result.returncode == 73

    # An unrelated final output triggers the automatic rollback. Keep the original
    # inode intact so the conflict can be removed after recovery has been checked.
    saved = items[1].destination.with_suffix(".original")
    if operation == "finish":
        items[1].destination.rename(saved)
        items[1].destination.write_bytes(b"Unrelated output")
    result = subprocess.run(
        [sys.executable, "-c", ROLLBACK_CHILD, str(database), operation, checkpoint],
        timeout=20,
    )
    assert result.returncode == 74
    assert items[0].destination.read_bytes() == (
        b"replacement 0" if checkpoint == "linked" else b"original 0"
    )

    # A second restart must reuse an owned restore link or accept an already
    # restored destination. Repeating the same failure must leave originals intact.
    for _ in range(2):
        store = JobStore(database)
        try:
            journal = ReplacementJournal(store)
            if operation == "finish":
                with pytest.raises(ValueError, match="changed before replacement"):
                    journal.finish("repair", CancellationToken())
                assert items[1].destination.read_bytes() == b"Unrelated output"
            else:
                journal.discard("repair")
                assert items[1].destination.read_bytes() == b"original 1"
            assert items[0].destination.read_bytes() == b"original 0"
        finally:
            store.close()

    if operation == "finish":
        items[1].destination.unlink()
        saved.rename(items[1].destination)
        store = JobStore(database)
        try:
            ReplacementJournal(store).finish("repair", CancellationToken())
            assert [item.destination.read_bytes() for item in items] == [
                b"replacement 0",
                b"replacement 1",
            ]
        finally:
            store.close()
