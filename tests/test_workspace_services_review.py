"""Workspace ownership survives startup selection, cancellation, and shutdown."""

import wave
from pathlib import Path
from threading import Event
from typing import Never

import pytest
from editor.test_verifier_ui import action
from encoding.helpers import pcm_input, request
from outputs.helpers import image_drive
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.application.extraction_tasks.model import TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.extraction_context import ExtractionContext
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workspace_services import WorkspaceServices


def _pending_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, str]:
    directory = tmp_path / "normal"
    output = tmp_path / "output"
    output.mkdir()
    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1], {}, output)
    tasks = ExtractionTasks(directory)
    try:
        with monkeypatch.context() as patch:

            def unavailable(*_args: object) -> Never:
                raise OSError("Output temporarily unavailable")

            patch.setattr(tasks._journal, "finish", unavailable)
            result = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.FAILED
        assert tasks.store.load(plan.job_id).status == TaskStatus.PUBLISHING
    finally:
        tasks.close()
    return directory, plan.job_id


def test_initial_virtual_selection_survives_pending_normal_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot
) -> None:
    directory, identifier = _pending_publication(tmp_path, monkeypatch)
    window = MainWindow(settings=Preferences(directory / "current.cfg"))
    qtbot.addWidget(window)
    try:
        normal = window.controller.workspaces.current
        # main() selects --virtual immediately, before Qt processes worker signals.
        window.controller.load_virtual("quick")
        assert window.controller.virtual_workspace is not None
        assert window.controller.workspaces.current.directory != directory.resolve()
        qtbot.waitUntil(
            lambda: (
                normal.extractions.store.load(identifier).status == TaskStatus.COMPLETE
            ),
            timeout=10000,
        )
        qtbot.waitUntil(lambda: not window.controller.workspaces.busy, timeout=10000)
        assert window.controller.workspaces.select(directory) is normal
        restored = normal.extractions.store.load(identifier)
        assert restored.status == TaskStatus.COMPLETE
        assert restored.result is not None and restored.result.outputs
        assert all(item.path.is_file() for item in restored.result.outputs)
    finally:
        window.close()
        qtbot.waitUntil(lambda: window.controller.workspaces.closed, timeout=10000)


def test_shutdown_waits_for_catalog_reconciliation_and_preserves_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot
) -> None:
    directory, identifier = _pending_publication(tmp_path, monkeypatch)
    entered, release = Event(), Event()
    reconcile = ExtractionTasks.reconcile

    def delayed(self: ExtractionTasks, cancel: CancellationToken) -> None:
        entered.set()
        if not release.wait(5):
            raise TimeoutError("Test reconciliation was not released")
        reconcile(self, cancel)

    monkeypatch.setattr(ExtractionTasks, "reconcile", delayed)
    parent = QObject()
    services = WorkspaceServices(EngineBridge(parent), parent)
    try:
        workspace = services.select(directory)
        qtbot.waitUntil(entered.is_set)
        assert not services.shutdown()
        assert not services.closed and not workspace.encoders.closed
        assert (
            workspace.extractions.store.load(identifier).status == TaskStatus.PUBLISHING
        )
        release.set()
        qtbot.waitUntil(lambda: not services.busy)
        assert services.shutdown()
    finally:
        release.set()
        qtbot.waitUntil(services.shutdown, timeout=10000)

    tasks = ExtractionTasks(directory)
    try:
        reconcile(tasks, CancellationToken())
        restored = tasks.store.load(identifier)
        assert restored.status == TaskStatus.COMPLETE
        assert restored.result is not None and restored.result.outputs
        assert all(item.path.is_file() for item in restored.result.outputs)
    finally:
        tasks.close()


def test_shutdown_cancels_all_workspace_queues_before_closing_any(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot
) -> None:
    parent = QObject()
    services = WorkspaceServices(EngineBridge(parent), parent)
    normal = services.select(tmp_path / "normal")
    virtual = services.select(tmp_path / "virtual")
    assert normal.encoders is not virtual.encoders
    assert normal.extractions is not virtual.extractions
    assert services.select(normal.directory) is normal
    assert services.select(virtual.directory) is virtual
    sources = {
        workspace.directory: pcm_input(workspace.directory / "audio")
        for workspace in (normal, virtual)
    }
    entered = {source.path: Event() for source in sources.values()}
    release = Event()

    def blocked(*args: object, **_kwargs: object) -> Never:
        source, cancel = args[0], args[6]
        assert isinstance(source, Path) and isinstance(cancel, CancellationToken)
        entered[source].set()
        if not release.wait(5):
            raise TimeoutError("Test encoder was not released")
        cancel.check()
        raise AssertionError("Shutdown did not cancel this workspace's encoder")

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(blocked))
    identifiers = {}
    try:
        for workspace in (normal, virtual):
            identifiers[workspace.directory] = workspace.encoders.submit(
                (
                    request(
                        sources[workspace.directory], workspace.directory / "out.flac"
                    ),
                ),
                CancellationToken(),
            )
        qtbot.waitUntil(lambda: all(event.is_set() for event in entered.values()))
        assert services.busy
        with pytest.raises(RuntimeError, match="finish before switching"):
            services.select(tmp_path / "third")
        assert not services.shutdown()
        assert not normal.encoders.closed and not virtual.encoders.closed
        release.set()
        qtbot.waitUntil(lambda: not services.busy)
        for workspace in (normal, virtual):
            result = workspace.encoders.snapshots(identifiers[workspace.directory])
            assert result[0].status == EncodingStatus.INTERRUPTED
            assert sources[workspace.directory].path.is_file()
        assert services.shutdown()
        assert normal.encoders.closed and virtual.encoders.closed
    finally:
        release.set()
        qtbot.waitUntil(services.shutdown, timeout=10000)

    for directory in sources:
        queue = EncodingQueue(database=directory / "encoding.sqlite3")
        try:
            snapshots = queue.snapshots()
            assert len(snapshots) == 1
            assert snapshots[0].identifier == identifiers[directory][0]
            assert snapshots[0].status == EncodingStatus.INTERRUPTED
        finally:
            queue.close()


def test_cancelled_close_prompt_leaves_workspace_queue_and_catalog_usable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot
) -> None:
    source = tmp_path / "source.wav"
    with wave.open(str(source), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(bytes.fromhex("01000200") * 1000)
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    editor = EditorWindow(source, parent=window)
    window.show()
    window.show_document_window(editor)
    qtbot.waitUntil(lambda: editor.document is not None and not editor.busy)
    editor.select(10, 20)
    action(editor, "Delete").trigger()
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Cancel
    )
    try:
        workspace = window.controller.workspaces.current
        window.close()
        qtbot.waitUntil(lambda: not window.closing)
        assert not window.controller.workspaces.closed
        assert window.controller.workspaces.select(workspace.directory) is workspace
        assert workspace.extractions.store.pending() == ()
        retained = pcm_input(tmp_path / "audio")
        ids = workspace.encoders.submit(
            (request(retained, tmp_path / "after-cancel.flac"),), CancellationToken()
        )
        qtbot.waitUntil(lambda: not workspace.encoders.busy)
        assert workspace.encoders.snapshots(ids)[0].status == EncodingStatus.COMPLETE
        assert (tmp_path / "after-cancel.flac").is_file()
    finally:
        monkeypatch.setattr(
            QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
        )
        window.close()
        qtbot.waitUntil(lambda: window.controller.workspaces.closed, timeout=10000)


def test_fast_extraction_notifies_workspace_activity_without_queue_polling(
    tmp_path: Path, qtbot: QtBot
) -> None:
    parent = QObject()
    engine = EngineBridge(parent)
    services = WorkspaceServices(engine, parent)
    workspace = services.select(tmp_path / "state")
    qtbot.wait(1)
    services.timer.stop()
    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1], {}, tmp_path)
    activity = []
    results = []
    services.changed.connect(lambda: activity.append(services.busy))
    engine.completed.connect(results.append)
    try:
        engine.start(plan, ExtractionContext(drive, tasks=workspace.extractions))
        qtbot.waitUntil(lambda: bool(results))
        assert results[0].phase == JobPhase.COMPLETED
        assert activity and activity[0] and not activity[-1]
        assert not services.busy
    finally:
        qtbot.waitUntil(services.shutdown, timeout=10000)
