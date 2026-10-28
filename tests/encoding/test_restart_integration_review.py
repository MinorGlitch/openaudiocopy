"""Refused repair cleanup must keep its tasks and owned working audio actionable."""

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest
from external.test_accuraterip_provider import Transport
from fixtures.ctdb.repair.helpers import RECOVERY, drive, response

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient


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
    original = ExtractionJob(plan, optical, CancellationToken()).run()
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
            Transport(Response(200, RECOVERY)),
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
            task.request.artifact.path: task.request.artifact.path.read_bytes()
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
