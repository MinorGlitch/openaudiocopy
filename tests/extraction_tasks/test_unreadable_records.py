"""Saved extractions another version wrote are listed and removable, never fatal."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Never

import pytest
from PySide6.QtCore import QObject
from pytestqt.qtbot import QtBot
from support.builders import plan_for
from support.outputs import image_drive

from openaudiocopy.application.extraction_tasks.model import (
    TaskStatus,
    UnreadableExtraction,
)
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.application.extraction_tasks.store import _CODEC
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.persistence.records import RecordCodec
from openaudiocopy.persistence.schema import open_database
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.workflows.extraction_tasks import ExtractionTasksDialog
from openaudiocopy.ui.workspace_services import WorkspaceServices

OTHER_FORMAT = "written-by-another-version"


def stopped_extraction(tasks: ExtractionTasks, output: Path) -> ExtractionPlan:
    """Save an extraction that was cancelled while reading."""
    source = image_drive()
    plan = plan_for(source, [1], output)
    token = CancellationToken()

    def stop(event: JobProgress) -> None:
        if event.phase == JobPhase.READING:
            token.cancel()

    assert tasks.start(plan, source, token, stop).phase == JobPhase.CANCELLED
    return plan


def interrupted_publication(
    tasks: ExtractionTasks, output: Path, monkeypatch: pytest.MonkeyPatch
) -> ExtractionPlan:
    """Save an extraction whose output replacement was registered, not done."""
    source = image_drive()
    plan = plan_for(source, [1], output)

    with monkeypatch.context() as patch:

        def unavailable(*_args: object) -> Never:
            raise OSError("Output temporarily unavailable")

        patch.setattr(tasks._journal, "finish", unavailable)
        result = tasks.start(plan, source, CancellationToken(), lambda _: None)

    assert result.phase == JobPhase.FAILED
    assert tasks.store.load(plan.job_id).status == TaskStatus.PUBLISHING
    return plan


def rewrite_record(directory: Path, identifier: str, column: str, value: str) -> None:
    with closing(sqlite3.connect(directory / "extractions.sqlite3")) as db, db:
        db.execute(f"UPDATE extractions SET {column}=? WHERE id=?", (value, identifier))


@pytest.fixture
def output(tmp_path: Path) -> Path:
    folder = tmp_path / "output"
    folder.mkdir()
    return folder


@pytest.mark.parametrize(
    ("column", "value"),
    [("format", OTHER_FORMAT), ("record", '{"record": "unknown", "fields": {}}')],
    ids=["another format", "damaged record"],
)
def test_an_unreadable_record_is_listed_beside_the_readable_ones(
    tmp_path: Path, output: Path, column: str, value: str
) -> None:
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        unreadable = stopped_extraction(tasks, output)
        readable = stopped_extraction(tasks, output)
        saved = tasks.store.load(unreadable.job_id)
        working = saved.working
        rewrite_record(tmp_path / "state", unreadable.job_id, column, value)

        assert [task.identifier for task in tasks.store.pending()] == [readable.job_id]
        (entry,) = tasks.store.unreadable()
        assert entry.identifier == unreadable.job_id
        assert entry.title == unreadable.album.title
        assert entry.status == TaskStatus.STOPPED
        assert entry.working == working
        assert (entry.device, entry.inode) == (
            working.stat().st_dev,
            working.stat().st_ino,
        )
        assert entry.publication == saved.publication
        assert tasks.store.has_pending()
        with pytest.raises(ValueError, match="cannot read"):
            tasks.store.load(unreadable.job_id)

        tasks.reconcile(CancellationToken())
    finally:
        tasks.close()


def test_discarding_an_unreadable_record_removes_its_working_folder(
    tmp_path: Path, output: Path
) -> None:
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        plan = stopped_extraction(tasks, output)
        working = tasks.store.load(plan.job_id).working
        rewrite_record(tmp_path / "state", plan.job_id, "format", OTHER_FORMAT)

        tasks.discard_unreadable(plan.job_id)

        assert not working.exists()
        assert output.is_dir()
        assert not tasks.store.unreadable()
        assert not tasks.store.has_pending()
        with pytest.raises(ValueError, match="unavailable"):
            tasks.discard_unreadable(plan.job_id)
    finally:
        tasks.close()


def test_a_replaced_working_folder_is_not_deleted(tmp_path: Path, output: Path) -> None:
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        plan = stopped_extraction(tasks, output)
        working = tasks.store.load(plan.job_id).working
        rewrite_record(tmp_path / "state", plan.job_id, "format", OTHER_FORMAT)
        working.rename(tmp_path / "moved")
        working.mkdir()
        (working / "someone-elses.wav").write_bytes(b"audio")

        with pytest.raises(ValueError, match="replaced"):
            tasks.discard_unreadable(plan.job_id)

        assert (working / "someone-elses.wav").exists()
        assert len(tasks.store.unreadable()) == 1
    finally:
        tasks.close()


def test_an_unreadable_record_without_its_folder_is_just_removed(
    tmp_path: Path, output: Path
) -> None:
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        plan = stopped_extraction(tasks, output)
        tasks.store.load(plan.job_id).working.rename(tmp_path / "moved")
        rewrite_record(tmp_path / "state", plan.job_id, "format", OTHER_FORMAT)

        tasks.discard_unreadable(plan.job_id)

        assert not tasks.store.has_pending()
        assert (tmp_path / "moved").is_dir()
    finally:
        tasks.close()


def test_a_registered_output_replacement_is_finished_without_the_record(
    tmp_path: Path, output: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        plan = interrupted_publication(tasks, output, monkeypatch)
        working = tasks.store.load(plan.job_id).working
        published = [
            plan.output_directory / file.filename for file in plan.output.files
        ]
        assert not any(path.exists() for path in published)
        rewrite_record(tmp_path / "state", plan.job_id, "format", OTHER_FORMAT)

        # While the replacement is unfinished the working files are needed.
        with pytest.raises(ValueError, match="still needed"):
            tasks.discard_unreadable(plan.job_id)
        assert working.is_dir()

        tasks.reconcile(CancellationToken())

        assert all(path.is_file() for path in published)
        tasks.discard_unreadable(plan.job_id)
        assert not working.exists()
        assert all(path.is_file() for path in published)
    finally:
        tasks.close()


def test_the_dialog_offers_only_discard_for_an_unreadable_record(
    tmp_path: Path, output: Path, qtbot: QtBot
) -> None:
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        unreadable = stopped_extraction(tasks, output)
        readable = stopped_extraction(tasks, output)
        working = tasks.store.load(unreadable.job_id).working
        rewrite_record(tmp_path / "state", unreadable.job_id, "format", OTHER_FORMAT)

        dialog = ExtractionTasksDialog(tasks)
        qtbot.addWidget(dialog)
        dialog.show()
        qtbot.waitUntil(lambda: not dialog.busy)

        assert [item.identifier for item in dialog.items] == [
            readable.job_id,
            unreadable.job_id,
        ]
        dialog.list.setCurrentRow(1)
        assert isinstance(dialog.items[1], UnreadableExtraction)
        assert "Saved by another version" in dialog.list.item(1).text()
        assert not dialog.resume.isEnabled()
        assert not dialog.results.isEnabled()
        assert dialog.discard.isEnabled()
        assert "cannot read this saved extraction" in dialog.status.text()
        assert str(working) in dialog.status.text()

        dialog.discard.click()
        qtbot.waitUntil(lambda: not dialog.busy and len(dialog.items) == 1)

        assert not working.exists()
        assert [item.identifier for item in dialog.items] == [readable.job_id]
    finally:
        tasks.close()


class Colour(StrEnum):
    RED = "red"


class Shade(StrEnum):
    RED = "crimson"


@dataclass(frozen=True)
class Saved:
    name: str
    colour: Colour
    sizes: tuple[int, ...] = ()


def variant(**changes: object) -> str:
    """Return the fingerprint of a record class that differs from Saved."""
    annotations = dict(Saved.__annotations__) | changes
    namespace = {"__annotations__": annotations, "__module__": Saved.__module__}
    cls = dataclass(frozen=True)(type("Saved", (), namespace))
    cls.__qualname__ = Saved.__qualname__
    return RecordCodec(cls).fingerprint


def test_the_fingerprint_follows_the_shape_of_the_saved_classes() -> None:
    current = RecordCodec(Saved).fingerprint

    assert RecordCodec(Saved).fingerprint == current
    assert variant() == current
    assert variant(added=int) != current
    assert variant(name=bytes) != current
    assert variant(sizes=tuple[str, ...]) != current
    assert variant(sizes=tuple[int, ...] | None) != current
    assert variant(colour=Shade) != current
    assert len(_CODEC.fingerprint) == 64


@pytest.mark.parametrize(
    "content",
    [None, b"this is not a database"],
    ids=["another table layout", "not a database"],
)
def test_an_unusable_database_is_set_aside_unchanged(
    tmp_path: Path, content: bytes | None
) -> None:
    path = tmp_path / "state.sqlite3"
    if content is None:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE earlier (value)")
            db.execute("INSERT INTO earlier VALUES ('kept')")
    else:
        path.write_bytes(content)
    original = path.read_bytes()

    db, set_aside = open_database(path, ("CREATE TABLE current (value)",))
    try:
        assert set_aside is not None
        assert set_aside.parent == tmp_path
        assert set_aside.name.startswith("state.set-aside-")
        assert set_aside.read_bytes() == original
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == [("current",)]
    finally:
        db.close()

    db, set_aside = open_database(path, ("CREATE TABLE current (value)",))
    db.close()
    assert set_aside is None


def test_the_workspace_reports_catalogs_it_set_aside(
    tmp_path: Path, qtbot: QtBot
) -> None:
    directory = tmp_path / "workspace"
    directory.mkdir()
    for name in ("extractions.sqlite3", "encoding.sqlite3"):
        with closing(sqlite3.connect(directory / name)) as db, db:
            db.execute("CREATE TABLE earlier (value)")
    notices: list[str] = []
    parent = QObject()
    services = WorkspaceServices(EngineBridge(parent), parent)
    services.notice.connect(notices.append)

    try:
        workspace = services.select(directory)
        qtbot.waitUntil(lambda: not services.busy)

        assert workspace.extractions.store.set_aside is not None
        assert workspace.encoders.store.set_aside is not None
        assert isinstance(workspace.encoders.store, JobStore)
        (notice,) = [text for text in notices if "set aside" in text]
        assert workspace.extractions.store.set_aside.name in notice
        assert workspace.encoders.store.set_aside.name in notice
        assert not workspace.extractions.store.has_pending()
    finally:
        assert services.shutdown()


def test_a_saved_task_carries_the_columns_that_describe_it(
    tmp_path: Path, output: Path
) -> None:
    tasks = ExtractionTasks(tmp_path / "state")
    try:
        plan = stopped_extraction(tasks, output)
        task = tasks.store.load(plan.job_id)
        tasks.store.save(replace(task, publication="publication-1"))
    finally:
        tasks.close()

    with closing(sqlite3.connect(tmp_path / "state" / "extractions.sqlite3")) as db, db:
        row = db.execute(
            "SELECT status, format, title, working, device, inode, publication "
            "FROM extractions"
        ).fetchone()

    assert row == (
        TaskStatus.STOPPED.value,
        _CODEC.fingerprint,
        plan.album.title,
        str(task.working),
        str(task.device),
        str(task.inode),
        "publication-1",
    )
