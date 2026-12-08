"""A queue catalog holding records of another format is set aside, not loaded."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from support.encoding import pcm_input, request

from openaudiocopy.encoding.model import EncodingSnapshot, EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.store import _RECORD_FORMAT, JobStore

# SQLite's user version of a catalog nothing has stamped, and one stamped by a
# version whose record classes differ.
UNSTAMPED = 0
OTHER_VERSION = 5


def stamp(path: Path, value: int | None = None) -> int:
    """Read a catalog's format stamp, or overwrite it."""
    with closing(sqlite3.connect(path)) as db, db:
        if value is not None:
            db.execute(f"PRAGMA user_version = {value}")
        (current,) = db.execute("PRAGMA user_version").fetchone()
    return current


def queued_identifiers(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as db, db:
        return [identifier for (identifier,) in db.execute("SELECT id FROM tasks")]


def queued(tmp_path: Path, identifier: str) -> EncodingSnapshot:
    source = pcm_input(tmp_path / identifier)
    return EncodingSnapshot(
        identifier=identifier,
        request=request(source, tmp_path / f"{identifier}.flac"),
    )


def catalog_with_queued_task(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "encoding.sqlite3"
    store = JobStore(path)
    try:
        store.add_tasks((queued(tmp_path, "first"),))
    finally:
        store.close()
    return path, "first"


def test_a_new_catalog_is_stamped_with_the_record_format(tmp_path: Path) -> None:
    path = tmp_path / "encoding.sqlite3"

    store = JobStore(path)
    store.close()

    assert store.set_aside is None
    assert stamp(path) == _RECORD_FORMAT.stamp != UNSTAMPED


def test_a_catalog_of_the_current_format_keeps_its_queue(tmp_path: Path) -> None:
    path, identifier = catalog_with_queued_task(tmp_path)

    queue = EncodingQueue(database=path)
    try:
        assert queue.store.set_aside is None
        (snapshot,) = queue.snapshots()
        assert snapshot.identifier == identifier
        # A task found at startup waits for the user; nothing is encoded.
        assert snapshot.status == EncodingStatus.INTERRUPTED
    finally:
        queue.close()


@pytest.mark.parametrize("earlier", [UNSTAMPED, OTHER_VERSION])
def test_queued_work_of_another_format_is_set_aside(
    tmp_path: Path, earlier: int
) -> None:
    path, identifier = catalog_with_queued_task(tmp_path)
    stamp(path, earlier)

    queue = EncodingQueue(database=path)
    try:
        set_aside = queue.store.set_aside
        assert set_aside is not None
        assert queue.snapshots() == ()
        assert not queue.interrupted_batches()
    finally:
        queue.close()

    # The earlier catalog is kept as it was; the new one starts empty.
    assert queued_identifiers(set_aside) == [identifier]
    assert stamp(set_aside) == earlier
    assert queued_identifiers(path) == []
    assert stamp(path) == _RECORD_FORMAT.stamp


@pytest.mark.parametrize("earlier", [UNSTAMPED, OTHER_VERSION])
def test_a_catalog_without_format_dependent_records_is_kept(
    tmp_path: Path, earlier: int
) -> None:
    # A publication journal and the saved-rips list store plain documents.
    path = tmp_path / "publications.sqlite3"
    store = JobStore(path)
    store.save_publication("replace:job", {"complete": False, "items": []})
    store.close()
    stamp(path, earlier)

    reopened = JobStore(path)
    try:
        assert reopened.set_aside is None
        assert reopened.publication("replace:job") == {"complete": False, "items": []}
    finally:
        reopened.close()

    assert stamp(path) == _RECORD_FORMAT.stamp


def test_the_catalog_that_replaces_a_set_aside_one_takes_new_work(
    tmp_path: Path,
) -> None:
    path, _ = catalog_with_queued_task(tmp_path)
    stamp(path, OTHER_VERSION)

    store = JobStore(path)
    try:
        store.add_tasks((queued(tmp_path, "second"),))
        (snapshot,) = store.tasks()
        assert snapshot.identifier == "second"
        assert snapshot.request == queued(tmp_path, "second").request
    finally:
        store.close()

    reopened = JobStore(path)
    reopened.close()
    assert reopened.set_aside is None
