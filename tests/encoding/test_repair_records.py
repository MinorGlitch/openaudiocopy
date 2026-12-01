"""Finish interrupted reports from saved validation without changing read results."""

import json
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import CodecValidation, ValidationKind
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.repair_records import RepairRecords
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.manifest import album_manifest_bytes, album_rips
from openaudiocopy.outputs.replacement import (
    Replacement,
    ReplacementJournal,
    file_sha256,
)

CHILD = """
import os, sys
from pathlib import Path
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.outputs.replacement import ReplacementJournal
store = JobStore(Path(sys.argv[1]))
original = os.replace
def interrupted(source, destination):
    original(source, destination)
    if Path(destination).name == sys.argv[2]:
        os._exit(73)
os.replace = interrupted
ReplacementJournal(store).finish("repair", CancellationToken())
"""


JOB = "a" * 32
# The repaired extraction as its album manifest records it.
ORIGINAL = {"plan": {"job_id": JOB}, "original_reads": ["unchanged"]}


def saved_rips(directory: Path) -> list[dict]:
    return album_rips((directory / "job.json").read_bytes())


def prepare_records(tmp_path: Path) -> tuple[Path, Path, CodecValidation]:
    database = tmp_path / "queue.sqlite3"
    staging = tmp_path / "staging"
    staging.mkdir()
    checksum = PcmChecksums()
    checksum.update(b"\x01\x00\x02\x00" * 800)
    validation = CodecValidation(
        kind=ValidationKind.LOSSY_AUDIO,
        source_frames=800,
        decoded=checksum.digest(),
        encoder_delay=576,
        encoder_padding=928,
    )
    report = {"outputs": [{"path": "track.mp3", "validation": None}]}
    items = []
    for name in ("repair.json", "job.json"):
        source = staging / name
        destination = tmp_path / name
        expected = None
        if name == "job.json":
            source.write_bytes(album_manifest_bytes([{**ORIGINAL, "repair": report}]))
            destination.write_bytes(album_manifest_bytes([ORIGINAL]))
            expected = file_sha256(destination, CancellationToken())
        else:
            source.write_text(json.dumps(report), encoding="utf-8")
        items.append(Replacement(source, destination, expected))
    store = JobStore(database)
    try:
        store.save_validation("encoded-track", validation)
        ReplacementJournal(store).register(
            "repair",
            tuple(items),
            staging,
            records=RepairRecords(
                report=staging / "repair.json",
                manifest=staging / "job.json",
                job_id=JOB,
                output_tasks=("encoded-track",),
            ),
        )
    finally:
        store.close()
    return database, staging, validation


@pytest.mark.process
@pytest.mark.parametrize("checkpoint", ["repair.json", "job.json"])
def test_record_completion_recovers_after_process_exit(
    tmp_path: Path, checkpoint: str
) -> None:
    database, _staging, validation = prepare_records(tmp_path)
    child = subprocess.run(
        [sys.executable, "-c", CHILD, str(database), checkpoint], timeout=20
    )
    assert child.returncode == 73
    assert not (tmp_path / "repair.json").exists()
    assert saved_rips(tmp_path) == [ORIGINAL]
    store = JobStore(database)
    try:
        journal = ReplacementJournal(store)
        journal.finish("repair", CancellationToken())
        report = json.loads((tmp_path / "repair.json").read_text())
        assert report["outputs"][0]["validation"] == asdict(validation)
        assert saved_rips(tmp_path) == [{**ORIGINAL, "repair": report}]
        before = (tmp_path / "job.json").read_bytes()
        journal.finish("repair", CancellationToken())
        assert (tmp_path / "job.json").read_bytes() == before
    finally:
        store.close()


@pytest.mark.parametrize("problem", ["changed-report", "missing-validation"])
def test_incomplete_or_changed_results_cannot_publish_repair(
    tmp_path: Path, problem: str
) -> None:
    database, staging, _validation = prepare_records(tmp_path)
    store = JobStore(database)
    try:
        if problem == "changed-report":
            (staging / "repair.json").write_text('{"unrelated": true}')
            message = "record changed"
        else:
            store.save_validation("encoded-track", None)
            message = "no completed codec validation"
        with pytest.raises(ValueError, match=message):
            ReplacementJournal(store).finish("repair", CancellationToken())
        assert not (tmp_path / "repair.json").exists()
        assert saved_rips(tmp_path) == [ORIGINAL]
    finally:
        store.close()
