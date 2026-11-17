"""Saved native records must not invent omitted identity or audio settings."""

import json
import sqlite3
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from encoding.helpers import pcm_input, request
from writing.test_calibration import identity
from writing.test_preparation import wave_file

from openaudiocopy.application.writing.calibration import (
    create_test_disc,
    load_test_disc,
    write_test_disc,
)
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.application.writing.storage import load_project, save_project
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.checksums import (
    ChecksumAlgorithm,
    ChecksumDefinition,
    ChecksumPurpose,
    ChecksumResult,
    PcmCoverage,
    result_from_dict,
)
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.encoding.model import EncodingSnapshot
from openaudiocopy.encoding.store import JobStore


def test_queue_rejects_missing_saved_preset_identity(tmp_path: Path) -> None:
    path = tmp_path / "queue.sqlite3"
    snapshot = EncodingSnapshot(
        identifier="saved-task",
        request=request(pcm_input(tmp_path / "pcm"), tmp_path / "output.flac"),
    )
    store = JobStore(path)
    try:
        store.add_tasks((snapshot,))
        assert store.tasks() == (snapshot,)
    finally:
        store.close()

    with sqlite3.connect(path) as db:
        payload = json.loads(db.execute("SELECT request FROM tasks").fetchone()[0])
        del payload["fields"]["preset"]["fields"]["identifier"]
        db.execute("UPDATE tasks SET request=?", (json.dumps(payload),))

    store = JobStore(path)
    try:
        with pytest.raises(ValueError, match="Invalid saved"):
            store.tasks()
    finally:
        store.close()


def test_disc_project_rejects_missing_saved_pre_emphasis(tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    wave_file(source, 300 * 588)
    token = CancellationToken()
    opened = open_files((source,), token)
    opened = replace(
        opened,
        project=replace(
            opened.project,
            tracks=(replace(opened.project.tracks[0], pre_emphasis=True),),
        ),
    )
    path = tmp_path / "disc.oacdisc"
    save_project(opened, path, token)
    assert load_project(path, token).project == opened.project

    payload = json.loads(path.read_text())
    del payload["disc"]["tracks"][0]["pre_emphasis"]
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="current schema"):
        load_project(path, token)


@pytest.mark.parametrize("field", ["read_offset_frames", "processing", "complete"])
def test_checksum_rejects_missing_saved_coverage(field: str) -> None:
    result = ChecksumResult(
        track_number=1,
        definition=ChecksumDefinition(ChecksumAlgorithm.CRC32),
        purpose=ChecksumPurpose.COPY,
        value="12345678",
        origin="openaudiocopy",
        run_id="saved-copy",
        coverage=PcmCoverage(
            disc_toc="0" * 64,
            start_frame=0,
            frame_count=588,
            read_offset_frames=113,
            complete=True,
        ),
    )
    payload = asdict(result)
    assert result_from_dict(payload) == result
    coverage = payload["coverage"]
    assert isinstance(coverage, dict)
    del coverage[field]
    with pytest.raises(ValueError, match="current schema"):
        result_from_dict(payload)


def test_calibration_rejects_missing_saved_write_options(tmp_path: Path) -> None:
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    test = create_test_disc(tmp_path / "tests", identity(), token)
    burned = write_test_disc(
        service, test, backend.media, WriteOptions(), token, lambda _: None
    )
    assert load_test_disc(test.receipt, token) == burned
    original = test.receipt.read_text()

    for field in ("write_offset", "simulate", "codes"):
        payload = json.loads(original)
        del payload["options"][field]
        test.receipt.write_text(json.dumps(payload))
        with pytest.raises(ValueError, match="current schema"):
            load_test_disc(test.receipt, token)
