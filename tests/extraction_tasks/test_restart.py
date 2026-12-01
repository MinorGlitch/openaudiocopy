"""Durable extraction through the ordinary virtual-drive and output paths."""

import subprocess
import sys
import wave
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.small_disc import LOW, PCM, drive

from openaudiocopy.application.extraction_tasks.model import TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan


@pytest.mark.parametrize("operation", list(ExtractionOperation))
def test_durable_extraction_uses_the_normal_pipeline(
    tmp_path: Path, operation: ExtractionOperation
) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        operation=operation,
    )
    service = ExtractionTasks(tmp_path / "state")
    try:
        result = service.start(plan, source, CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert not service.store.pending()
        assert not list(output.glob(".oac-extraction-*"))
        if operation.writes_audio:
            with wave.open(str(result.outputs[0].path)) as stream:
                assert stream.readframes(stream.getnframes()) == PCM
    finally:
        service.close()


def test_pending_cleanup_finishes_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(source.info, source.layout, [1], {}, output)
    tasks = ExtractionTasks(tmp_path / "state")

    def refuse_cleanup(*_args: object) -> None:
        raise OSError("Output volume temporarily unavailable")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(tasks, "_cleanup", refuse_cleanup)
            result = tasks.start(plan, source, CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.COMPLETED
    finally:
        tasks.close()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        task = tasks.store.load(plan.job_id)
        assert task.status == TaskStatus.CLEANING and task.can_finish
        assert task.working.is_dir()
        finished = tasks.resume(plan.job_id, CancellationToken(), lambda _: None)
        assert finished == result
        assert not task.working.exists()
        assert not tasks.store.has_pending()
    finally:
        tasks.close()


@pytest.mark.process
@pytest.mark.parametrize("point", ("publication", "linked", "cleanup"))
def test_forced_process_termination_after_reading_can_finish(
    tmp_path: Path, point: str
) -> None:
    child = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("restart_child.py")),
            str(tmp_path),
            point,
        ],
        capture_output=True,
        text=True,
    )
    assert child.returncode == 23, child.stdout + child.stderr
    identifier = (tmp_path / "id").read_text()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        tasks.reconcile(CancellationToken())
        task = tasks.store.load(identifier)
        if tasks.store.pending():
            result = tasks.resume(identifier, CancellationToken(), lambda _: None)
        else:
            result = task.result
        assert result is not None
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert not tasks.store.pending()
        with wave.open(str(result.outputs[0].path)) as audio:
            assert audio.readframes(audio.getnframes()) == PCM
        assert len(result.tracks[0].passes) == 2
    finally:
        tasks.close()


@pytest.mark.process
def test_forced_process_termination_while_reading_cannot_be_resumed(
    tmp_path: Path,
) -> None:
    child = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).with_name("restart_child.py")),
            str(tmp_path),
            "reading",
        ],
        capture_output=True,
        text=True,
    )
    assert child.returncode == 23, child.stdout + child.stderr
    identifier = (tmp_path / "id").read_text()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        tasks.reconcile(CancellationToken())
        (task,) = tasks.store.pending()
        assert task.identifier == identifier
        assert task.status == TaskStatus.READING
        assert task.result is None and not task.can_finish
        with pytest.raises(ValueError, match="extract the disc again"):
            tasks.resume(identifier, CancellationToken(), lambda _: None)
        assert tasks.store.load(identifier) == task
        assert task.working.is_dir()

        tasks.discard(identifier)
        assert not task.working.exists()
        assert not tasks.store.pending()
        assert not list((tmp_path / "outputs").iterdir())
    finally:
        tasks.close()


def test_cancelled_reading_keeps_results_but_cannot_be_resumed(tmp_path: Path) -> None:
    source = drive()
    output = tmp_path / "outputs"
    output.mkdir()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        output,
        ExtractionSettings(read_mode=ReadMode.SECURE, secure=LOW),
        operation=ExtractionOperation.TEST_COPY,
    )
    token = CancellationToken()

    def progress(event: JobProgress) -> None:
        if event.phase == JobPhase.READING and event.track_done:
            token.cancel()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        cancelled = tasks.start(plan, source, token, progress)
        assert cancelled.phase == JobPhase.CANCELLED
    finally:
        tasks.close()

    tasks = ExtractionTasks(tmp_path / "state")
    try:
        tasks.reconcile(CancellationToken())
        (task,) = tasks.store.pending()
        assert task.status == TaskStatus.STOPPED and not task.can_finish
        assert task.result == cancelled
        with pytest.raises(ValueError, match="extract the disc again"):
            tasks.resume(plan.job_id, CancellationToken(), lambda _: None)

        tasks.discard(plan.job_id)
        assert not task.working.exists()
        assert not tasks.store.pending()
    finally:
        tasks.close()


def test_unavailable_working_folder_does_not_hide_other_saved_jobs(
    tmp_path: Path, qtbot: QtBot
) -> None:
    from support.outputs import image_drive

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

    from support.outputs import image_drive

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

    from support.outputs import image_drive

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
