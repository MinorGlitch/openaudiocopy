"""Independent saved-extraction workflow regressions."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.planning.plan import (
    make_plan,
)


def test_unavailable_working_folder_does_not_hide_other_saved_jobs(
    tmp_path: Path, qtbot: QtBot
) -> None:
    from outputs.helpers import image_drive

    from openaudiocopy.core.jobs.model import JobProgress
    from openaudiocopy.ui.workflows.extraction_tasks import ExtractionTasksDialog

    source = image_drive()
    output = tmp_path / "output"
    output.mkdir()
    tasks = ExtractionTasks(tmp_path / "state")
    plans = [make_plan(source.info, source.layout, [1], {}, output) for _ in range(2)]
    try:
        for plan in plans:
            token = CancellationToken()

            def stop(event: JobProgress, token: CancellationToken = token) -> None:
                if event.phase == JobPhase.READING:
                    token.cancel()

            assert tasks.start(plan, source, token, stop).phase == JobPhase.CANCELLED
        missing = tasks.store.load(plans[0].job_id)
        missing.working.rename(tmp_path / "unavailable")
        dialog = ExtractionTasksDialog(tasks)
        qtbot.addWidget(dialog)
        dialog.show()
        qtbot.waitUntil(lambda: not dialog.busy)
        assert plans[1].job_id in {task.identifier for task in dialog.items}, (
            dialog.status.text()
        )
    finally:
        tasks.close()


def test_library_write_failure_does_not_hide_published_audio(
    tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from outputs.helpers import image_drive

    from openaudiocopy.application.extraction_records import ExtractionRecords
    from openaudiocopy.core.jobs.model import JobResult
    from openaudiocopy.core.models.checksums import ChecksumPurpose
    from openaudiocopy.library.model import DiscRecord, TrackRecord
    from openaudiocopy.library.repository import Library
    from openaudiocopy.outputs.logfile import read_report
    from openaudiocopy.ui.engine_bridge import EngineBridge
    from openaudiocopy.ui.extraction_context import ExtractionContext

    source = image_drive()
    output = tmp_path / "output"
    output.mkdir()
    plan = make_plan(source.info, source.layout, [1], {}, output)
    record = DiscRecord(
        tracks=tuple(
            TrackRecord(t.number, start=t.start, duration=t.sectors)
            for t in source.layout.tracks
        ),
        lead_out=source.layout.lead_out,
    )
    records = ExtractionRecords(tmp_path / "library.sqlite3", record)

    def fail_library(self: ExtractionRecords, result: JobResult) -> None:
        raise sqlite3.OperationalError("database is locked")

    save_library = ExtractionRecords.save
    monkeypatch.setattr(ExtractionRecords, "save", fail_library)
    tasks = ExtractionTasks(tmp_path / "state")
    bridge = EngineBridge()
    results: list[JobResult] = []
    bridge.completed.connect(results.append)
    try:
        bridge.start(
            plan, ExtractionContext(drive=source, tasks=tasks, records=records)
        )
        qtbot.waitUntil(lambda: bool(results), timeout=10000)
        assert list(plan.output_directory.glob("*.wav"))
        assert results[-1].phase == JobPhase.COMPLETED, results[-1].failure
        assert results[-1].outputs
        assert any(
            "checksum history" in warning.lower() for warning in results[-1].warnings
        )
        assert results[-1].log_path is not None
        saved_report = read_report(results[-1].log_path)
    finally:
        bridge.cancel()
        qtbot.waitUntil(lambda: not bridge.busy)
        tasks.close()

    monkeypatch.setattr(ExtractionRecords, "save", save_library)
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        task = tasks.store.load(plan.job_id)
        assert task.history_pending
        assert not task.working.exists()
        original_files = {
            item.path: item.path.read_bytes() for item in results[-1].outputs
        }
        tasks.reconcile(CancellationToken())
        assert not tasks.store.pending()
        assert ChecksumPurpose.COPY in {
            checksum.purpose
            for checksum in Library(records.path).get(record.identifier).checksums
        }
        assert all(path.read_bytes() == pcm for path, pcm in original_files.items())
    finally:
        tasks.close()
    assert "Could not save checksum history" in saved_report


def test_saved_extractions_offers_resume_only_for_unfinished_encoding(
    tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typing import Never

    from outputs.helpers import image_drive

    from openaudiocopy.core.jobs.model import JobProgress
    from openaudiocopy.core.models.encoding import OutputPreset
    from openaudiocopy.encoding.flac import FlacAdapter
    from openaudiocopy.ui.workflows.extraction_tasks import ExtractionTasksDialog

    source = image_drive()
    for name in ("stopped", "encoding"):
        (tmp_path / name).mkdir()
    stopped = make_plan(source.info, source.layout, [1], {}, tmp_path / "stopped")
    encoding = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path / "encoding",
        encodings=(OutputPreset(),),
    )
    token = CancellationToken()

    def stop(event: JobProgress) -> None:
        if event.phase == JobPhase.READING:
            token.cancel()

    def unavailable(*_args: object, **_kwargs: object) -> Never:
        raise OSError("Encoder temporarily unavailable")

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        assert tasks.start(stopped, source, token, stop).phase == JobPhase.CANCELLED
        with monkeypatch.context() as patch:
            patch.setattr(FlacAdapter, "encode", unavailable)
            failed = tasks.start(encoding, source, CancellationToken(), lambda _: None)
        assert failed.phase == JobPhase.FAILED

        dialog = ExtractionTasksDialog(tasks)
        qtbot.addWidget(dialog)
        dialog.show()
        qtbot.waitUntil(lambda: not dialog.busy)
        assert [task.identifier for task in dialog.items] == [
            stopped.job_id,
            encoding.job_id,
        ]

        assert "Stopped" in dialog.list.item(0).text()
        assert not dialog.resume.isEnabled() and not dialog.keep.isEnabled()
        assert dialog.results.isEnabled() and dialog.discard.isEnabled()
        assert "Extract the disc again" in dialog.status.text()

        dialog.list.setCurrentRow(1)
        assert "Encoding unfinished" in dialog.list.item(1).text()
        assert dialog.resume.isEnabled() and dialog.keep.isEnabled()
        assert "Nothing is in the album folder yet" in dialog.status.text()
        assert str(encoding.output_directory) in dialog.status.text()

        dialog.list.setCurrentRow(0)
        working = dialog.items[0].working
        assert working.is_dir()
        dialog.discard.click()
        qtbot.waitUntil(lambda: not dialog.busy and len(dialog.items) == 1)
        assert not working.exists()
        assert dialog.items[0].identifier == encoding.job_id

        with qtbot.waitSignal(dialog.resume_requested) as requested:
            dialog.resume.click()
        assert requested.args == [dialog.items[0]]
    finally:
        tasks.close()
