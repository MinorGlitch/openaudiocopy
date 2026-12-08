"""The extraction catalog saves each task atomically and releases its lock."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from support.small_disc import drive

from openaudiocopy.application.extraction_tasks.model import ExtractionTask, TaskStatus
from openaudiocopy.application.extraction_tasks.store import ExtractionStore
from openaudiocopy.core.models.encoding import AudioTags, front_cover
from openaudiocopy.core.planning.plan import make_plan


def task_for(path: Path, artwork: bytes) -> ExtractionTask:
    source = drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        path,
        tags=AudioTags(pictures=front_cover(artwork)),
    )
    return ExtractionTask(plan=plan, working=path, device=0, inode=0)


def test_saved_task_restores_artwork_and_status(tmp_path: Path) -> None:
    path = tmp_path / "tasks.sqlite3"
    task = replace(task_for(tmp_path, b"cover"), status=TaskStatus.STOPPED)
    store = ExtractionStore(path)
    try:
        store.save(task)
        assert store.pending() == (task,)
    finally:
        store.close()

    with closing(sqlite3.connect(path)) as connection, connection:
        (record,) = connection.execute("SELECT record FROM extractions").fetchone()
        assert connection.execute("SELECT count(*) FROM assets").fetchone() == (1,)
    assert '"asset"' in record and '"bytes"' not in record

    reopened = ExtractionStore(path)
    try:
        assert reopened.load(task.identifier) == task
        reopened.remove(task.identifier)
        assert not reopened.has_pending()
    finally:
        reopened.close()


def test_failed_save_rolls_back_the_task_and_its_new_artwork(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = task_for(tmp_path, b"first cover")
    updated = replace(
        task,
        plan=replace(task.plan, tags=AudioTags(pictures=front_cover(b"second cover"))),
    )
    store = ExtractionStore(tmp_path / "tasks.sqlite3")
    try:
        store.save(task)
        save_asset = store._save_asset

        def fail(digest: str, data: bytes) -> None:
            save_asset(digest, data)
            raise OSError("Interrupted asset publication")

        with monkeypatch.context() as patch:
            patch.setattr(store, "_save_asset", fail)
            with pytest.raises(OSError, match="Interrupted"):
                store.save(updated)
        assert store.load(task.identifier) == task

        store.save(updated)
        assert store.load(task.identifier) == updated
    finally:
        store.close()


def test_database_open_failure_releases_extraction_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "tasks.sqlite3"

    def fail(*args: object, **kwargs: object) -> None:
        raise sqlite3.OperationalError("connection unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", fail)
        with pytest.raises(sqlite3.OperationalError, match="connection unavailable"):
            ExtractionStore(path)

    ExtractionStore(path).close()
