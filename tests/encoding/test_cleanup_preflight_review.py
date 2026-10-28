"""Known ownership refusals preserve a completed repair's pending cleanup."""

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.maintenance import QueueMaintenance
from openaudiocopy.encoding.queue import EncodingQueue

from .test_restart_verifier import _CRASH_BEFORE_CLEANUP

_CRASH_AFTER_COMMIT = """
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tests"))
from tests.encoding.test_restart_verifier import _failed_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.queue import EncodingQueue
database, _, _, batch, _ = _failed_repair(Path(sys.argv[1]))
queue = EncodingQueue(database=database)
original = EncodingQueue._release
def interrupted(self, source, **kwargs):
    document = self.store.publication("replace:" + batch)
    if document and document["complete"]:
        os._exit(75)
    original(self, source, **kwargs)
EncodingQueue._release = interrupted
identifiers = tuple(item.identifier for item in queue.snapshots())
for identifier in identifiers:
    queue.retry(identifier)
queue.wait(identifiers, CancellationToken())
raise AssertionError("The requested crash point was not reached")
"""


@pytest.mark.parametrize("route", ["startup", "discard"])
def test_completed_repair_refuses_changed_capture_before_removing_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _CRASH_BEFORE_CLEANUP, str(tmp_path)], timeout=30
    )
    assert result.returncode == 74
    database = tmp_path / "queue.sqlite3"
    with sqlite3.connect(database) as db:
        (raw,) = db.execute(
            "SELECT document FROM publications WHERE id LIKE 'replace:%'"
        ).fetchone()
    document = json.loads(raw)
    staging = Path(document["staging"])
    before = {path: path.read_bytes() for path in staging.rglob("*") if path.is_file()}
    final_outputs = {
        Path(item["destination"]): Path(item["destination"]).read_bytes()
        for item in document["items"]
    }
    source = Path(document["cleanup_source"])
    original_source = source.with_suffix(".retained")
    source.rename(original_source)
    source.write_bytes(b"An unrelated replacement capture")
    if route == "discard":
        monkeypatch.setattr(QueueMaintenance, "start", lambda self, pool: None)

    queue = EncodingQueue(database=database)
    try:
        tasks = queue.snapshots()
        if route == "startup":
            queue.wait(tuple(task.identifier for task in tasks), CancellationToken())
        else:
            with pytest.raises(ValueError, match="Repair source changed"):
                queue.discard(tasks[0].identifier)
        assert queue.snapshots() == tasks
        assert source.read_bytes() == b"An unrelated replacement capture"
        assert staging.exists()
        assert before == {path: path.read_bytes() for path in before}

        source.unlink()
        original_source.rename(source)
        if route == "startup":
            queue.retry_cleanup()
            queue.wait(tuple(task.identifier for task in tasks), CancellationToken())
            assert not queue.maintenance.pending()
        else:
            queue.discard(tasks[0].identifier)
            assert not queue.snapshots()
        assert not staging.exists()
        assert not source.exists()
        assert final_outputs == {path: path.read_bytes() for path in final_outputs}
    finally:
        queue.close()


@pytest.mark.parametrize("changed", [None, "capture", "output"])
def test_discard_committed_unsettled_repair_validates_then_cleans(
    tmp_path: Path, changed: str | None
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _CRASH_AFTER_COMMIT, str(tmp_path)], timeout=30
    )
    assert result.returncode == 75
    database = tmp_path / "queue.sqlite3"
    with sqlite3.connect(database) as db:
        (raw,) = db.execute(
            "SELECT document FROM publications WHERE id LIKE 'replace:%'"
        ).fetchone()
    document = json.loads(raw)
    staging = Path(document["staging"])
    capture = Path(document["cleanup_source"])
    final_outputs = {
        Path(item["destination"]): Path(item["destination"]).read_bytes()
        for item in document["items"]
    }
    queue = EncodingQueue(database=database)
    try:
        tasks = queue.snapshots()
        assert document["complete"] and not document["cleaned"]
        assert any(task.error for task in tasks)
        before = {
            path: path.read_bytes() for path in staging.rglob("*") if path.is_file()
        }
        if changed is not None:
            target = capture if changed == "capture" else next(iter(final_outputs))
            retained = target.with_suffix(".retained")
            target.rename(retained)
            target.write_bytes(b"Unrelated replacement")
            with pytest.raises(ValueError, match="changed"):
                queue.discard(tasks[0].identifier)
            assert queue.snapshots() == tasks
            assert before == {path: path.read_bytes() for path in before}
            assert target.read_bytes() == b"Unrelated replacement"
            target.unlink()
            retained.rename(target)

        queue.discard(tasks[0].identifier)
        assert not queue.snapshots()
        assert not staging.exists()
        assert not capture.exists()
        assert final_outputs == {path: path.read_bytes() for path in final_outputs}
    finally:
        queue.close()
