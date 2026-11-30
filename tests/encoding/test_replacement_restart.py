"""A repair commit can reconcile a process exit between any two file moves."""

import subprocess
import sys
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.replacement import (
    Replacement,
    ReplacementJournal,
    file_sha256,
)

# Replacing one file takes two moves: the original steps aside to its backup,
# then the new file takes its name. Undoing it takes the two in reverse.
MOVES_PER_FILE = 2

# Exit after the given number of moves made by one journal operation.
CHILD = """
import os, sys
from pathlib import Path
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.replacement import ReplacementJournal
store = JobStore(Path(sys.argv[1]))
operation, remaining = sys.argv[2], int(sys.argv[3])
original = os.rename
def interrupted(source, destination):
    global remaining
    original(source, destination)
    remaining -= 1
    if remaining == 0:
        os._exit(73)
os.rename = interrupted
journal = ReplacementJournal(store)
if operation == "finish":
    journal.finish("repair", CancellationToken())
else:
    journal.discard("repair")
"""


def interrupt(database: Path, operation: str, moves: int) -> None:
    result = subprocess.run(
        [sys.executable, "-c", CHILD, str(database), operation, str(moves)],
        timeout=20,
    )
    assert result.returncode == 73


def registered(tmp_path: Path, count: int) -> tuple[Path, list[Replacement]]:
    database = tmp_path / "jobs.sqlite3"
    staging = tmp_path / ".repair-stage-test"
    staging.mkdir()
    items = []
    for index in range(count):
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
    try:
        ReplacementJournal(store).register("repair", tuple(items), staging)
    finally:
        store.close()
    return database, items


@pytest.mark.parametrize("changed", [False, True])
def test_replacement_commit_resumes_or_rolls_back_owned_files(
    tmp_path: Path, changed: bool
) -> None:
    database, items = registered(tmp_path, 3)
    interrupt(database, "finish", MOVES_PER_FILE)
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
            assert items[0].staged.read_bytes() == b"replacement 0"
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
def test_an_exit_between_the_two_moves_of_a_file_loses_neither_version(
    tmp_path: Path, operation: str
) -> None:
    database, items = registered(tmp_path, 2)
    # The second file's original has stepped aside; nothing holds its name.
    interrupt(database, "finish", MOVES_PER_FILE + 1)
    assert items[0].destination.read_bytes() == b"replacement 0"
    assert not items[1].destination.exists()

    store = JobStore(database)
    try:
        journal = ReplacementJournal(store)
        if operation == "finish":
            journal.finish("repair", CancellationToken())
            expected = [b"replacement 0", b"replacement 1"]
        else:
            journal.discard("repair")
            expected = [b"original 0", b"original 1"]
            assert [item.staged.read_bytes() for item in items] == [
                b"replacement 0",
                b"replacement 1",
            ]
        assert [item.destination.read_bytes() for item in items] == expected
    finally:
        store.close()


@pytest.mark.parametrize("operation", ["finish", "discard"])
@pytest.mark.parametrize("checkpoint", ["taken back", "restored"])
def test_rollback_resumes_after_termination(
    tmp_path: Path, operation: str, checkpoint: str
) -> None:
    database, items = registered(tmp_path, 2)
    interrupt(database, "finish", MOVES_PER_FILE)

    # An unrelated final output triggers the automatic rollback. The original
    # is kept aside so the conflict can be removed after recovery was checked.
    saved = items[1].destination.with_suffix(".original")
    if operation == "finish":
        items[1].destination.rename(saved)
        items[1].destination.write_bytes(b"Unrelated output")
    interrupt(database, operation, 1 if checkpoint == "taken back" else 2)
    if checkpoint == "taken back":
        # The new file is back under its staged name, the original not yet.
        assert not items[0].destination.exists()
        assert items[0].staged.read_bytes() == b"replacement 0"
    else:
        assert items[0].destination.read_bytes() == b"original 0"

    # A second restart continues from wherever the files are. Repeating the
    # same failure must leave the originals intact.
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
