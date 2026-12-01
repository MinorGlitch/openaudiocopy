"""A repair commit can reconcile a process exit between any two file moves."""

from pathlib import Path

import pytest
from support.encoding_restart import MOVES_PER_FILE, interrupt, registered

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.replacement import ReplacementJournal, RollbackError


@pytest.mark.process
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


@pytest.mark.process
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


@pytest.mark.process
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


@pytest.mark.process
@pytest.mark.parametrize("operation", ["finish", "discard"])
@pytest.mark.parametrize("foreign", ["changed", "symlink", "dangling"])
def test_rollback_refuses_a_foreign_backup_and_remains_recoverable(
    tmp_path: Path, operation: str, foreign: str
) -> None:
    database, items = registered(tmp_path, 2)
    interrupt(database, "finish", MOVES_PER_FILE)
    assert items[0].destination.read_bytes() == b"replacement 0"

    backup = items[0].staged.parent / "rollback" / "0"
    assert backup.read_bytes() == b"original 0"
    original = tmp_path / "original-0.kept"
    backup.rename(original)
    if foreign == "changed":
        backup.write_bytes(b"Something else under the backup's name")
    else:
        # The right bytes behind a link are still not the journal's own file.
        target = tmp_path / "elsewhere.bin"
        if foreign == "symlink":
            target.write_bytes(b"original 0")
        backup.symlink_to(target)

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

            # Nothing was moved: neither version of the first file is lost.
            assert store.publication("replace:repair") == before
            assert items[0].destination.read_bytes() == b"replacement 0"
            assert items[1].destination.read_bytes() == (
                b"Unrelated final output" if operation == "finish" else b"original 1"
            )
            assert backup.is_symlink() == (foreign != "changed")
        finally:
            store.close()

    backup.unlink()
    original.rename(backup)
    store = JobStore(database)
    try:
        journal = ReplacementJournal(store)
        if operation == "finish":
            with pytest.raises(ValueError, match="changed before replacement"):
                journal.finish("repair", CancellationToken())
            assert items[1].destination.read_bytes() == b"Unrelated final output"
        else:
            journal.discard("repair")
            assert items[1].destination.read_bytes() == b"original 1"
        assert items[0].destination.read_bytes() == b"original 0"
        assert items[0].staged.read_bytes() == b"replacement 0"
    finally:
        store.close()
