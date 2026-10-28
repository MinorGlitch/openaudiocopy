"""Independent repair restart probes for staged evidence and cleanup durability."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from external.test_accuraterip_provider import Transport
from fixtures.ctdb.repair.helpers import RECOVERY, drive, response

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_model import RepairContext
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient


def _failed_repair(root: Path) -> tuple[Path, JobResult, RepairContext, str, Path]:
    source = drive()
    xml = root / "ctdb.xml"
    xml.write_bytes(response())
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        root,
        ExtractionSettings(
            use_accuraterip=False, use_ctdb=True, allow_ctdb_repair=True
        ),
        ctdb_file=xml,
        create_cue=True,
        encodings=(OutputPreset(),),
        keep_wave=True,
    )
    original = ExtractionJob(plan, source, CancellationToken()).run()
    assert original.failure is None
    provider = CTDBProvider(
        ResourceClient(
            Transport(Response(200, RECOVERY)),
            ResponseCache(root / "cache.sqlite3"),
        )
    )
    context = prepare_repair(
        plan, original, provider, FetchMode.ONLINE, CancellationToken()
    )
    proposal = assess_repair(
        context, 42, provider, FetchMode.ONLINE, CancellationToken()
    )
    database = root / "queue.sqlite3"
    queue = EncodingQueue(database=database)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("Injected offline encoder failure")

    try:
        with (
            patch.object(FlacAdapter, "encode", staticmethod(fail)),
            pytest.raises(ValueError, match="Injected offline"),
        ):
            apply_repair(proposal, CancellationToken(), queue=queue)
        batch_id = queue.snapshots()[0].request.batch_id
        assert batch_id is not None
        staging = next(plan.output_directory.glob(".repair-stage-*"))
        return database, original, context, batch_id, staging
    finally:
        queue.close()


@pytest.mark.parametrize("changed", ["wav", "replacement", "manifest", "cue"])
def test_restart_rejects_changed_prevalidated_repair_files(
    tmp_path: Path, changed: str
) -> None:
    database, original, context, _batch, staging = _failed_repair(tmp_path)
    preserved = {
        path: hashlib.sha256(path.read_bytes()).digest()
        for path, _ in context.file_hashes
    }
    if changed == "manifest":
        selected = staging / "job.json"
    elif changed == "cue":
        selected = next((staging / "outputs").glob("*.cue"))
    else:
        selected = next((staging / "outputs").glob("*.wav"))

    before = selected.stat()
    content = bytearray(selected.read_bytes())
    if changed == "replacement":
        replacement = selected.with_suffix(".foreign")
        replacement.write_bytes(content)
        replacement.replace(selected)
    else:
        content[1044 if changed == "wav" else 0] ^= 1
        selected.write_bytes(content)
        # The checksum must catch changed content even with original timestamps.
        os.utime(selected, ns=(before.st_atime_ns, before.st_mtime_ns))

    queue = EncodingQueue(database=database)
    try:
        identifiers = tuple(item.identifier for item in queue.snapshots())
        for identifier in identifiers:
            queue.retry(identifier)
        results = queue.wait(identifiers, CancellationToken())
        assert any(item.error for item in results)
        assert preserved == {
            path: hashlib.sha256(path.read_bytes()).digest() for path in preserved
        }
        assert context.source.path.exists()
        assert staging.exists()
        assert original.log_path is not None and original.log_path.exists()
    finally:
        queue.close()


_CRASH_BEFORE_CLEANUP = """
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tests"))
from tests.encoding.test_restart_verifier import _failed_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.replacement import ReplacementJournal

database, _, _, _, _ = _failed_repair(Path(sys.argv[1]))
queue = EncodingQueue(database=database)
original = ReplacementJournal.cleanup
def interrupted(self, batch, *args):
    if self.store.batch_settled(batch):
        os._exit(74)
    original(self, batch, *args)
ReplacementJournal.cleanup = interrupted
identifiers = tuple(item.identifier for item in queue.snapshots())
for identifier in identifiers:
    queue.retry(identifier)
queue.wait(identifiers, CancellationToken())
raise AssertionError("The requested crash point was not reached")
"""


@pytest.mark.parametrize("changed_output", [False, True])
def test_restart_reconciles_cleanup_after_tasks_were_already_settled(
    tmp_path: Path,
    changed_output: bool,
) -> None:
    crashed = subprocess.run(
        [sys.executable, "-c", _CRASH_BEFORE_CLEANUP, str(tmp_path)], timeout=30
    )
    assert crashed.returncode == 74
    if changed_output:
        with sqlite3.connect(tmp_path / "queue.sqlite3") as db:
            row = db.execute(
                "SELECT document FROM publications WHERE id LIKE 'replace:%'"
            ).fetchone()
        saved = json.loads(row[0])
        selected = next(
            Path(item["destination"])
            for item in saved["items"]
            if Path(item["destination"]).suffix == ".wav"
        )
        before = selected.stat()
        data = bytearray(selected.read_bytes())
        data[1044] ^= 1
        selected.write_bytes(data)
        os.utime(selected, ns=(before.st_atime_ns, before.st_mtime_ns))

    queue = EncodingQueue(database=tmp_path / "queue.sqlite3")
    try:
        tasks = queue.snapshots()
        queue.wait(tuple(item.identifier for item in tasks), CancellationToken())
        assert len(tasks) == 2
        assert all(item.status == EncodingStatus.COMPLETE for item in tasks)
        assert all(not item.error for item in tasks)
        batch_id = tasks[0].request.batch_id
        assert batch_id is not None
        document = queue.store.publication("replace:" + batch_id)
        assert document is not None and document["complete"]
        if changed_output:
            assert not document["cleaned"]
            assert document["cleanup_error"]
            assert Path(document["staging"]).exists()
            assert Path(document["cleanup_source"]).exists()
            assert queue.maintenance.pending()
        else:
            assert document["cleaned"]
            assert not Path(document["staging"]).exists()
            assert not Path(document["cleanup_source"]).exists()
    finally:
        queue.close()
