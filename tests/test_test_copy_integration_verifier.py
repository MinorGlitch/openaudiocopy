"""Independent probes for run history and failure reporting."""

import sqlite3
from pathlib import Path

import pytest
from extraction_jobs import saved_manifest
from outputs.helpers import image_drive

from openaudiocopy.application.extraction import extract
from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress, JobResult, PassStatus
from openaudiocopy.core.models.checksums import ChecksumPurpose
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.model import AlbumMetadata, DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.library.schema import VERSION
from openaudiocopy.outputs.logfile import read_report
from openaudiocopy.outputs.report import result_text, save_report


def _seed() -> DiscRecord:
    drive = image_drive()
    return DiscRecord(
        metadata=AlbumMetadata(title="Saved album", disc_number=2, disc_count=3),
        tracks=tuple(
            TrackRecord(
                t.number, title=f"Saved {t.number}", start=t.start, duration=t.sectors
            )
            for t in drive.layout.tracks
        ),
        lead_out=drive.layout.lead_out,
        tags=(("COMMENT", "first"), ("COMMENT", "second")),
    )


def test_history_failure_is_visible_in_both_log_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )

    def unavailable(_result: JobResult) -> None:
        raise sqlite3.OperationalError("database is locked")

    records = ExtractionRecords(tmp_path / "library.sqlite", _seed())
    monkeypatch.setattr(
        ExtractionRecords, "save", lambda self, result: unavailable(result)
    )
    result = extract(
        plan,
        drive,
        CancellationToken(),
        lambda _: None,
        None,
        FetchMode.OFFLINE,
        records=records,
    )
    assert result.phase == JobPhase.COMPLETED
    assert result.outputs and result.outputs[0].path.is_file()
    assert any("Could not save checksum history" in w for w in result.warnings)
    text = result_text(result)
    assert "Warning: Could not save checksum history" in text
    assert "database is locked" in text and "No errors occurred" in text
    assert result.log_path is not None and read_report(result.log_path) == text

    exported = tmp_path / "export.log"
    save_report(exported, text, overwrite=True)
    assert exported.read_bytes() == result.log_path.read_bytes()


def test_cancelled_copy_persists_only_completed_test_history(tmp_path: Path) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )
    cancel = CancellationToken()
    seed = _seed()
    records = ExtractionRecords(tmp_path / "library.sqlite", seed)

    def progress(event: JobProgress) -> None:
        if event.phase == JobPhase.READING:
            cancel.cancel()

    result = extract(
        plan, drive, cancel, progress, None, FetchMode.OFFLINE, records=records
    )
    assert result.phase == JobPhase.CANCELLED
    test = result.tracks[0].pass_result(ReadPass.TEST)
    assert test is not None and test.status == PassStatus.COMPLETE
    assert not result.outputs
    restored = Library(records.path).get(seed.identifier)
    assert restored.metadata == seed.metadata and restored.tags == seed.tags
    assert {c.purpose for c in restored.checksums} <= {
        ChecksumPurpose.TEST,
        ChecksumPurpose.VERIFICATION,
    }
    assert ChecksumPurpose.TEST in {c.purpose for c in restored.checksums}
    assert result.log_path and "Extraction cancelled" in read_report(result.log_path)


def test_history_round_trip_preserves_metadata_and_reimport_identity(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
    )
    seed = _seed()
    records = ExtractionRecords(tmp_path / "library.sqlite", seed)
    result = extract(
        plan,
        drive,
        CancellationToken(),
        lambda _: None,
        None,
        FetchMode.OFFLINE,
        records=records,
    )
    assert result.phase == JobPhase.COMPLETED
    original = Library(records.path).get(seed.identifier)

    reopened = Library(records.path)
    assert reopened.get(seed.identifier) == original
    assert reopened.commit(reopened.preview([original])).unchanged == 1
    reopened.save_checksums(seed, original.checksums)
    assert reopened.get(seed.identifier) == original
    with sqlite3.connect(records.path) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone() == (
            VERSION,
        )
        assert db.execute("SELECT content_hash FROM discs").fetchone() == (
            original.content_hash,
        )


def test_encoding_failure_logs_completed_reads_and_failed_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        operation=ExtractionOperation.TEST_COPY,
        encodings=(OutputPreset(),),
    )

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("encoder output unavailable")

    monkeypatch.setattr(FlacAdapter, "encode", fail)
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        stopped = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert stopped.phase == JobPhase.FAILED and not stopped.outputs
        assert stopped.retained_audio
        assert all(p.is_file() for p in stopped.retained_audio)
        # The log is written with the outputs, once nothing is left to encode
        # or the finished files are kept.
        assert not [p for p in plan.output_directory.iterdir() if p.is_file()]

        result = tasks.keep(plan.job_id, CancellationToken(), lambda _: None)
    finally:
        tasks.close()

    assert result.phase == JobPhase.FAILED and not result.outputs
    assert len(result.encodings) == 1 and result.encodings[0].status == "Failed"
    assert all(p.status == PassStatus.COMPLETE for p in result.tracks[0].passes)
    assert not result.retained_audio
    assert not any(p.exists() for p in stopped.retained_audio)
    assert result.log_path
    text = read_report(result.log_path)
    assert "Encoder error" in text and "encoder output unavailable" in text
    assert "Copy aborted" in text
    assert "Copy OK" not in text
    assert result.directory
    manifest = saved_manifest(result)
    assert manifest["result"]["encodings"][0]["status"] == "Failed"
