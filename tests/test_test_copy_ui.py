"""Real commands, history, output failures and exported extraction logs."""

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.extraction_jobs import run_extraction, saved_manifest
from support.metadata_ui import window_for
from support.outputs import image_drive

from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import (
    JobPhase,
    JobProgress,
    JobResult,
    PassComparison,
    PassStatus,
    TrackStatus,
)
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
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.workflows.engine_extraction import (
    EngineExtractionDialog,
    EngineResultsDialog,
)


@pytest.mark.parametrize(
    "command",
    [
        "test_tracks",
        "test_copy_wav",
        "test_copy_compressed",
        "test_image_wav",
        "test_image_compressed",
    ],
)
def test_commands_run_passes_persist_results_and_export_same_log(
    qtbot: QtBot, tmp_path: Path, command: str
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    controller.settings.update(
        {"directories/mode": "specified", "directories/path": str(tmp_path)}
    )
    controller.disc.tracks[0].copy_crc = "11223344"
    controller.execute(command)
    dialog = window.active_dialog
    assert isinstance(dialog, EngineExtractionDialog)
    assert not window.menus.actions[command].property("unimplemented")
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
    result = dialog.job_result
    assert result is not None and result.phase == JobPhase.COMPLETED, result
    # This small read-only fixture has no tray mechanism. The full virtual
    # workspace exercises supported locking through the hardware interfaces.
    assert result.warnings == (
        "Drive tray locking is unavailable.",
        "The drive's read-speed request was not accepted.",
    )
    assert all(t.test_crc for t in controller.disc.tracks)
    if command == "test_tracks":
        assert controller.disc.tracks[0].copy_crc == "11223344"
        assert not result.outputs
    else:
        assert all(t.test_crc == t.copy_crc for t in controller.disc.tracks)
        assert all(
            "Written" in t.copy_status and "Match" in t.copy_status
            for t in controller.disc.tracks
        )
        assert len(result.outputs) == (1 if "image" in command else 2)
    library = Library(controller.persistence.library_location())
    assert library.count() == 1
    stored = library.get(library.list_discs()[0][0])
    assert ChecksumPurpose.TEST in {c.purpose for c in stored.checksums}
    if command != "test_tracks":
        assert ChecksumPurpose.COPY in {c.purpose for c in stored.checksums}
    report = EngineResultsDialog(result, window)
    qtbot.addWidget(report)
    saved = tmp_path / "saved.log"
    report.save_log(saved)
    assert result.log_path and saved.read_bytes() == result.log_path.read_bytes()
    dialog.accept()


def test_output_failure_remains_visible_beside_matching_reads(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)

    def fail(*args: object) -> tuple[Path, ...]:
        raise OSError("output publication failed")

    monkeypatch.setattr("openaudiocopy.outputs.audio.publish_files", fail)
    dialog = window.controller.start_extraction(
        tmp_path, operation=ExtractionOperation.TEST_COPY
    )
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None)
    result = dialog.job_result
    # As in EAC, a file that cannot be written ends neither its track's
    # report nor the extraction; the run completes with errors.
    assert result is not None and result.phase == JobPhase.COMPLETED
    assert result.tracks[0].comparison == PassComparison.MATCH
    assert result.tracks[0].status == TrackStatus.FAILED
    assert not result.outputs
    assert result.output_errors
    assert all(not track.output_checked for track in result.tracks)
    text = window.controller.disc.tracks[0].copy_status
    assert "Failed" in text and "Match" in text
    assert result.log_path
    report = read_report(result.log_path)
    block = report[report.index("Track  1\n") : report.index("Track  2\n")]
    assert "\n     File write error\n" in block
    assert "\n     Copy OK\n" in block
    assert "There were errors" in report
    dialog.accept()


def test_checksum_persistence_preserves_concurrent_library_metadata(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    drive = controller.audio_drive
    assert drive is not None
    seed = record_from_disc(controller.disc, drive.layout, b"")
    library = Library(controller.persistence.library_location())
    library.save_metadata(seed, CancellationToken())
    dialog = controller.start_extraction(
        tmp_path, operation=ExtractionOperation.TEST_COPY
    )
    edited = replace(
        seed, metadata=replace(seed.metadata, title="Edited after planning")
    )
    library.save_metadata(edited, CancellationToken())
    dialog.start()
    qtbot.waitUntil(lambda: dialog.job_result is not None)
    stored = library.get(seed.identifier)
    assert stored.metadata.title == "Edited after planning"
    assert len(stored.checksums) >= 8
    dialog.accept()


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
    result = run_extraction(
        plan,
        drive,
        CancellationToken(),
        lambda _: None,
        provider=None,
        mode=FetchMode.OFFLINE,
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

    result = run_extraction(
        plan,
        drive,
        cancel,
        progress,
        provider=None,
        mode=FetchMode.OFFLINE,
        records=records,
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
    result = run_extraction(
        plan,
        drive,
        CancellationToken(),
        lambda _: None,
        provider=None,
        mode=FetchMode.OFFLINE,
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
    # The reads finished, so the track is reported as EAC reports a file it
    # could not write: Copy OK, a file write error and an erroneous summary.
    block = text[text.index("Track  1\n") : text.index("End of status report")]
    assert "\n     File write error\n" in block
    assert "\n     Copy OK\n" in block and "Copy aborted" not in block
    assert "There were errors" in block
    assert result.directory
    manifest = saved_manifest(result)
    assert manifest["result"]["encodings"][0]["status"] == "Failed"
