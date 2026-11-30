"""A backup that is not the original stops a rollback and stays recoverable."""

from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.replacement import ReplacementJournal, RollbackError

from .test_replacement_restart import MOVES_PER_FILE, interrupt, registered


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
