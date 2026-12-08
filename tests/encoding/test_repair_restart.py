"""Repair completion survives the dialog and preserves original read results."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from support.ctdb_repair import ORIGINAL, RECOVERY, drive, response
from support.encoding import decode
from support.encoding_restart import CRASH_BEFORE_CLEANUP, failed_repair
from support.extraction_jobs import run_extraction
from support.http import ScriptedTransport

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter, encode_flac
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.maintenance import QueueMaintenance
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.logfile import read_report


def test_repair_encoders_and_final_commit_resume_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = drive()
    xml = tmp_path / "ctdb.xml"
    xml.write_bytes(response())
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False, use_ctdb=True, allow_ctdb_repair=True
        ),
        ctdb_file=xml,
        create_cue=True,
        encodings=(OutputPreset(),),
        playlist=PlaylistSettings(enabled=True),
    )
    original = run_extraction(plan, source, CancellationToken())
    assert original.log_path is not None
    before = original.log_path.read_bytes()
    assert len(original.playlists) == 1
    playlist_bytes = original.playlists[0].read_bytes()
    provider = CTDBProvider(
        ResourceClient(
            ScriptedTransport(Response(200, RECOVERY)),
            ResponseCache(tmp_path / "cache.sqlite3"),
        )
    )
    context = prepare_repair(
        plan, original, provider, FetchMode.ONLINE, CancellationToken()
    )
    proposal = assess_repair(
        context, 42, provider, FetchMode.ONLINE, CancellationToken()
    )
    failed = True

    def encode(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> CodecValidation:
        if failed:
            raise OSError("Encoder temporarily unavailable")
        return encode_flac(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(encode))
    database = tmp_path / "private" / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    try:
        with pytest.raises(ValueError, match="temporarily unavailable"):
            apply_repair(proposal, CancellationToken(), queue=queue)
        assert original.log_path.read_bytes() == before
        assert original.playlists[0].read_bytes() == playlist_bytes
    finally:
        queue.close()
    failed = False
    queue = EncodingQueue(database=database)
    try:
        identifiers = tuple(item.identifier for item in queue.snapshots())
        assert len(identifiers) == 2
        for identifier in identifiers:
            queue.retry(identifier)
        finished = queue.wait(identifiers, CancellationToken())
        assert all(
            item.status == EncodingStatus.COMPLETE and not item.error
            for item in finished
        ), finished
        assert b"".join(decode(item.path) for item in original.outputs) == ORIGINAL
        assert original.log_path.read_bytes().startswith(before)
        assert original.playlists[0].read_bytes() == playlist_bytes
        assert "CTDB repair" in read_report(original.log_path)
        assert not context.source.path.exists()
        assert not tuple(plan.output_directory.glob(".repair-stage-*"))
    finally:
        queue.close()


_CRASH_AFTER_COMMIT = """
import os, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / "tests"))
from support.encoding_restart import failed_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.queue import EncodingQueue
database, _, _, batch, _ = failed_repair(Path(sys.argv[1]))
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


@pytest.mark.process
@pytest.mark.parametrize("route", ["startup", "discard"])
def test_completed_repair_refuses_changed_capture_before_removing_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", CRASH_BEFORE_CLEANUP, str(tmp_path)], timeout=30
    )
    assert result.returncode == 74
    database = tmp_path / "queue.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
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


@pytest.mark.process
@pytest.mark.parametrize("changed", [None, "capture", "output"])
def test_discard_committed_unsettled_repair_validates_then_cleans(
    tmp_path: Path, changed: str | None
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _CRASH_AFTER_COMMIT, str(tmp_path)], timeout=30
    )
    assert result.returncode == 75
    database = tmp_path / "queue.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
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


def test_refused_repair_discard_preserves_tasks_until_owned_root_returns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    optical = drive()
    xml = tmp_path / "ctdb.xml"
    xml.write_bytes(response())
    plan = make_plan(
        optical.info,
        optical.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False, use_ctdb=True, allow_ctdb_repair=True
        ),
        ctdb_file=xml,
        create_cue=True,
        encodings=(OutputPreset(),),
        keep_wave=True,
    )
    original = run_extraction(plan, optical, CancellationToken())
    assert original.log_path is not None
    original_paths = (
        *(item.path for item in original.outputs),
        *original.cue_sheets,
        original.log_path,
        plan.output_directory / plan.manifest_filename,
    )
    before = {
        path: hashlib.sha256(path.read_bytes()).digest() for path in original_paths
    }

    provider = CTDBProvider(
        ResourceClient(
            ScriptedTransport(Response(200, RECOVERY)),
            ResponseCache(tmp_path / "cache.sqlite3"),
        )
    )
    context = prepare_repair(
        plan, original, provider, FetchMode.ONLINE, CancellationToken()
    )
    proposal = assess_repair(
        context, 42, provider, FetchMode.ONLINE, CancellationToken()
    )

    def unavailable(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> None:
        raise OSError("Encoder temporarily unavailable")

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(unavailable))
    database = tmp_path / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    try:
        with pytest.raises(ValueError, match="temporarily unavailable"):
            apply_repair(proposal, CancellationToken(), queue=queue)
    finally:
        queue.close()

    queue = EncodingQueue(database=database)
    try:
        tasks = queue.snapshots()
        assert len(tasks) == 2
        retained = {
            task.request.source.path: task.request.source.path.read_bytes()
            for task in tasks
        }
        staging = next(plan.output_directory.glob(".repair-stage-*"))
        owned_root = staging.with_name(staging.name + "-owned")
        staging.rename(owned_root)
        staging.mkdir()
        for child in owned_root.iterdir():
            child.rename(staging / child.name)

        # The retained PCM still has its original identity. Only its registered
        # ancestor was replaced, so validation must precede deleting that PCM.
        with pytest.raises(ValueError, match="working directory was replaced"):
            queue.discard(tasks[0].identifier)
        assert {item.identifier for item in queue.snapshots()} == {
            item.identifier for item in tasks
        }
        assert retained == {path: path.read_bytes() for path in retained}

        for child in staging.iterdir():
            child.rename(owned_root / child.name)
        staging.rmdir()
        owned_root.rename(staging)
        queue.discard(tasks[0].identifier)
        assert not queue.snapshots()
        assert not staging.exists()
        assert context.source.path.exists()
        assert before == {
            path: hashlib.sha256(path.read_bytes()).digest() for path in before
        }
    finally:
        queue.close()


# Kept WAV files are the only audio rendered before encoding; their sheet is
# the first preset's, published after it.
@pytest.mark.parametrize("changed", ["wav", "manifest"])
def test_restart_rejects_changed_prevalidated_repair_files(
    tmp_path: Path, changed: str
) -> None:
    database, original, context, _batch, staging = failed_repair(tmp_path)
    preserved = {
        path: hashlib.sha256(path.read_bytes()).digest()
        for path, _ in context.file_hashes
    }
    if changed == "manifest":
        selected = staging / "job.json"
    else:
        selected = next((staging / "outputs").glob("*.wav"))

    before = selected.stat()
    content = bytearray(selected.read_bytes())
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


@pytest.mark.process
@pytest.mark.parametrize("changed_output", [False, True])
def test_restart_reconciles_cleanup_after_tasks_were_already_settled(
    tmp_path: Path,
    changed_output: bool,
) -> None:
    crashed = subprocess.run(
        [sys.executable, "-c", CRASH_BEFORE_CLEANUP, str(tmp_path)], timeout=30
    )
    assert crashed.returncode == 74
    if changed_output:
        with closing(sqlite3.connect(tmp_path / "queue.sqlite3")) as db, db:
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
