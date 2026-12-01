"""Encoder queues interrupted between durable steps, by child processes."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_model import RepairContext
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.replacement import (
    Replacement,
    ReplacementJournal,
    file_sha256,
)
from support.ctdb_repair import RECOVERY, drive, response
from support.extraction_jobs import run_extraction
from support.http import ScriptedTransport

# Replacing one file takes two moves: the original steps aside to its backup,
# then the new file takes its name. Undoing it takes the two in reverse.
MOVES_PER_FILE = 2


def failed_repair(root: Path) -> tuple[Path, JobResult, RepairContext, str, Path]:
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
    original = run_extraction(plan, source, CancellationToken())
    assert original.failure is None
    provider = CTDBProvider(
        ResourceClient(
            ScriptedTransport(Response(200, RECOVERY)),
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


CRASH_BEFORE_CLEANUP = """
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tests"))
from support.encoding_restart import failed_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.replacement import ReplacementJournal

database, _, _, _, _ = failed_repair(Path(sys.argv[1]))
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


def pending_cleanup(root: Path) -> dict:
    result = subprocess.run(
        [sys.executable, "-c", CRASH_BEFORE_CLEANUP, str(root)], timeout=30
    )
    assert result.returncode == 74
    # Backup includes the committed WAL left by the deliberately terminated process.
    with (
        closing(sqlite3.connect(root / "queue.sqlite3")) as source,
        closing(sqlite3.connect(root / "encoding.sqlite3")) as destination,
    ):
        source.backup(destination)
        (raw,) = destination.execute(
            "SELECT document FROM publications WHERE id LIKE 'replace:%'"
        ).fetchone()
    return json.loads(raw)
