"""Independent restart workflow regressions."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from recovery.jobs import start_job

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.application.layout import discover_drive_layout
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.demo.catalog import ALBUMS, Scenario
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode


def test_database_recovery_after_reinserting_the_same_virtual_disc(
    tmp_path: Path,
) -> None:
    workspace = open_workspace(
        tmp_path / "virtual", ALBUMS[1], Scenario.DATABASE_CONFIRM
    )
    workspace.backend.fast = True
    token = CancellationToken()
    layout = discover_drive_layout(workspace.drive, token).layout
    drive = workspace.drive.with_layout(layout)
    ar = AccurateRipProvider(workspace.resources)
    ctdb = CTDBProvider(workspace.resources)
    destination = tmp_path / "output"
    destination.mkdir()
    plan = make_plan(
        drive.info,
        layout,
        [track.number for track in layout.tracks],
        {},
        destination,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.MEDIUM, use_c2=True),
            use_ctdb=True,
            allow_ctdb_repair=True,
        ),
    )
    tasks = ExtractionTasks(tmp_path / "virtual" / "jobs")
    try:
        result = tasks.start(
            plan, drive, token, lambda _: None, ar, FetchMode.OFFLINE, ctdb
        )
        assert result.phase == JobPhase.FAILED

        workspace.backend.simulate_media_change("remove")
        workspace.backend.simulate_media_change("insert")
        inserted = workspace.prepare_drive(
            workspace.hardware.load(drive.info.identifier, token)
        )
        inserted = inserted.with_layout(discover_drive_layout(inserted, token).layout)
        assert inserted.layout.media_id != drive.layout.media_id
        outcome = tasks.recover(
            plan.job_id,
            inserted,
            token,
            lambda _: None,
            accuraterip=ar,
            ctdb=ctdb,
            mode=FetchMode.OFFLINE,
        )
        assert outcome.database_recovery[-1].completed, outcome.database_recovery[
            -1
        ].detail
    finally:
        tasks.close()


def test_saved_window_resume_updates_library_checksum_history(
    tmp_path: Path, qtbot: QtBot
) -> None:
    from outputs.helpers import image_drive

    from openaudiocopy.application.extraction_records import ExtractionRecords
    from openaudiocopy.core.jobs.model import JobProgress
    from openaudiocopy.core.models.checksums import ChecksumPurpose
    from openaudiocopy.core.models.operation import ExtractionOperation
    from openaudiocopy.library.model import DiscRecord, TrackRecord
    from openaudiocopy.library.repository import Library
    from openaudiocopy.preferences import Preferences
    from openaudiocopy.ui.main_window import MainWindow

    source = image_drive()
    library = tmp_path / "library.sqlite3"
    window = MainWindow(
        settings=Preferences(tmp_path / "current.cfg"), library_path=library
    )
    qtbot.addWidget(window)
    window.show()
    controller = window.controller
    qtbot.waitUntil(lambda: not controller.workspaces.runner.busy)
    controller.load_drive(source)
    tasks = controller.workspaces.current.extractions
    assert tasks is not None
    seed = DiscRecord(
        tracks=tuple(
            TrackRecord(t.number, start=t.start, duration=t.sectors)
            for t in source.layout.tracks
        ),
        lead_out=source.layout.lead_out,
    )
    records = ExtractionRecords(library, seed)
    destination = tmp_path / "output"
    destination.mkdir()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        destination,
        operation=ExtractionOperation.TEST_COPY,
    )
    token = CancellationToken()

    def cancel_copy(event: JobProgress) -> None:
        if event.phase == JobPhase.READING:
            token.cancel()

    original = tasks.start(plan, source, token, cancel_copy, records=records)
    assert original.phase == JobPhase.CANCELLED
    assert ChecksumPurpose.TEST in {
        c.purpose for c in Library(library).get(seed.identifier).checksums
    }
    results = []
    controller.engine.completed.connect(results.append)
    controller.extractions.resume(tasks.store.load(plan.job_id))
    qtbot.waitUntil(lambda: bool(results), timeout=10000)
    assert results[-1].phase == JobPhase.COMPLETED, results[-1].failure
    assert ChecksumPurpose.COPY in {
        c.purpose for t in results[-1].tracks for c in t.checksums
    }
    assert ChecksumPurpose.COPY in {
        c.purpose for c in Library(library).get(seed.identifier).checksums
    }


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


@pytest.mark.parametrize(
    "mode", (OutputMode.RANGE, OutputMode.INDICES, OutputMode.CATALOG)
)
@pytest.mark.parametrize("read_mode", list(ReadMode))
def test_resumed_other_modes_match_uninterrupted_audio(
    tmp_path: Path, mode: OutputMode, read_mode: ReadMode
) -> None:
    import wave

    from outputs.helpers import image_drive

    from openaudiocopy.core.jobs.model import JobProgress
    from openaudiocopy.core.models.catalog import CatalogSettings
    from openaudiocopy.core.models.units import SampleFramePosition, SampleRange

    source = image_drive()
    output = tmp_path / "output"
    output.mkdir()

    def plan_for(destination: Path) -> ExtractionPlan:
        return make_plan(
            source.info,
            source.layout,
            [1, 2],
            {},
            destination,
            ExtractionSettings(read_mode=read_mode),
            output_mode=mode,
            selection=SampleRange(
                SampleFramePosition(3 * 588 + 17), SampleFramePosition(26 * 588 + 29)
            )
            if mode == OutputMode.RANGE
            else None,
            catalog=CatalogSettings(0, 9999, 0, 0)
            if mode == OutputMode.CATALOG
            else None,
        )

    (tmp_path / "expected").mkdir()
    expected = start_job(plan_for(tmp_path / "expected"), source, CancellationToken())
    assert expected.phase == JobPhase.COMPLETED, expected.failure
    plan = plan_for(output)
    tasks = ExtractionTasks(tmp_path / "state")
    token = CancellationToken()

    def stop(event: JobProgress) -> None:
        if event.phase == JobPhase.READING and event.track_done > 0:
            token.cancel()

    try:
        partial = tasks.start(plan, source, token, stop)
        assert partial.phase == JobPhase.CANCELLED
    finally:
        tasks.close()
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        actual = tasks.resume(plan.job_id, source, CancellationToken(), lambda _: None)
        assert actual.phase == JobPhase.COMPLETED, actual.failure
        assert len(actual.outputs) == len(expected.outputs)
        for result, reference in zip(actual.outputs, expected.outputs, strict=True):
            with (
                wave.open(str(result.path)) as resumed,
                wave.open(str(reference.path)) as original,
            ):
                assert resumed.getnframes() == original.getnframes()
                assert resumed.readframes(resumed.getnframes()) == original.readframes(
                    original.getnframes()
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
