"""Publication retains originals across I/O failure and redirected paths."""

import subprocess
import sys
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs import replacement
from openaudiocopy.outputs.replacement import Removal, Replacement, file_sha256


@pytest.mark.parametrize("operation", ["replace", "add", "remove"])
def test_directory_sync_failure_restores_mutated_current_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    stage = tmp_path / "stage"
    stage.mkdir()
    destination = tmp_path / "output"
    if operation != "add":
        destination.write_bytes(b"original")
    source = stage / "new"
    source.write_bytes(b"replacement")
    token = CancellationToken()
    digest = file_sha256(destination, token) if operation != "add" else None
    failed = False
    original = replacement.sync_directory

    def sync(path: Path) -> None:
        nonlocal failed
        if path == tmp_path and not failed:
            failed = True
            raise OSError("Directory sync failed")
        original(path)

    monkeypatch.setattr(replacement, "sync_directory", sync)
    removals = ()
    if operation == "remove":
        assert digest is not None
        removals = (Removal(destination, digest),)
    with pytest.raises(OSError, match="Directory sync failed"):
        replacement.replace_outputs(
            ()
            if operation == "remove"
            else (Replacement(source, destination, digest),),
            stage,
            token,
            removals=removals,
        )

    if operation == "add":
        assert not destination.exists()
    else:
        assert destination.read_bytes() == b"original"


def test_removal_refuses_redirected_working_directory(tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    stage.mkdir()
    destination = tmp_path / "output"
    destination.write_bytes(b"original")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    store = JobStore(tmp_path / "jobs.sqlite")
    try:
        journal = replacement.ReplacementJournal(store)
        journal.register(
            "removal",
            (),
            stage,
            removals=(
                Removal(destination, file_sha256(destination, CancellationToken())),
            ),
        )
        stage.rename(tmp_path / "owned")
        stage.symlink_to(foreign, target_is_directory=True)
        with pytest.raises(ValueError, match="working directory was replaced"):
            journal.finish("removal", CancellationToken())
        assert destination.read_bytes() == b"original"
        assert not tuple(foreign.iterdir())
    finally:
        store.close()


@pytest.mark.process
@pytest.mark.parametrize("operation", ["finish", "discard"])
def test_removal_resumes_after_process_termination(
    tmp_path: Path, operation: str
) -> None:
    stage = tmp_path / "stage"
    stage.mkdir()
    destinations = (tmp_path / "first", tmp_path / "second")
    for destination in destinations:
        destination.write_bytes(destination.name.encode())
    database = tmp_path / "jobs.sqlite"
    store = JobStore(database)
    try:
        replacement.ReplacementJournal(store).register(
            "removal",
            (),
            stage,
            removals=tuple(
                Removal(path, file_sha256(path, CancellationToken()))
                for path in destinations
            ),
        )
    finally:
        store.close()

    child = """
import os, sys
from pathlib import Path
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.replacement import ReplacementJournal
store = JobStore(Path(sys.argv[1]))
original = os.rename
def interrupted(source, destination):
    original(source, destination)
    if Path(source).name == "first":
        os._exit(73)
os.rename = interrupted
ReplacementJournal(store).finish("removal", CancellationToken())
"""
    result = subprocess.run([sys.executable, "-c", child, str(database)], timeout=20)
    assert result.returncode == 73
    assert not destinations[0].exists()
    assert destinations[1].exists()

    store = JobStore(database)
    try:
        journal = replacement.ReplacementJournal(store)
        if operation == "finish":
            journal.finish("removal", CancellationToken())
            assert all(not path.exists() for path in destinations)
            journal.validate_cleanup("removal")
        else:
            journal.discard("removal")
            assert all(path.read_bytes() == path.name.encode() for path in destinations)
    finally:
        store.close()


def test_resumed_removal_refuses_reappeared_dangling_symlink(
    tmp_path: Path,
) -> None:
    stage = tmp_path / "stage"
    stage.mkdir()
    destination = tmp_path / "output"
    destination.write_bytes(b"original")
    store = JobStore(tmp_path / "jobs.sqlite")
    try:
        journal = replacement.ReplacementJournal(store)
        journal.register(
            "removal",
            (),
            stage,
            removals=(
                Removal(destination, file_sha256(destination, CancellationToken())),
            ),
        )
        journal.finish("removal", CancellationToken())
        document = store.publication("replace:removal")
        assert document is not None
        document["complete"] = False
        store.save_publication("replace:removal", document)
        destination.symlink_to(tmp_path / "missing")
        with pytest.raises(ValueError):
            journal.finish("removal", CancellationToken())
        assert destination.is_symlink()
    finally:
        store.close()
