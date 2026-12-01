"""Retain virtual selection while real saved encoder cleanup owns the workspace."""

import wave
from collections.abc import Callable
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Never
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot
from support.editor import action
from support.encoding import pcm_input, request
from support.encoding_restart import pending_cleanup
from support.outputs import image_drive

from openaudiocopy.application.extraction_tasks.model import TaskStatus
from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.maintenance import QueueMaintenance
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.editor.window import EditorWindow
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.extraction_context import ExtractionContext
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workspace_services import WorkspaceServices


@pytest.mark.process
@pytest.mark.parametrize("outcome", ["complete", "changed_output", "close"])
def test_startup_virtual_selection_waits_for_saved_encoder_cleanup(
    tmp_path: Path,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    document = pending_cleanup(tmp_path)
    outputs = {
        Path(item["destination"]): Path(item["destination"]).read_bytes()
        for item in document["items"]
    }
    if outcome == "changed_output":
        selected = next(iter(outputs))
        outputs[selected] = b"An unrelated output change"
        selected.write_bytes(outputs[selected])

    entered, release = Event(), Event()
    finish = QueueMaintenance.finish

    def delayed(self: QueueMaintenance, identifier: str) -> None:
        entered.set()
        if not release.wait(10):
            raise TimeoutError("Test did not release saved encoder cleanup")
        finish(self, identifier)

    def network_forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Virtual startup attempted a live request")

    monkeypatch.setattr(QueueMaintenance, "finish", delayed)
    monkeypatch.setattr(HttpxTransport, "send", network_forbidden)
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    controller = window.controller
    normal = controller.workspaces.current
    try:
        qtbot.waitUntil(entered.is_set)
        assert controller.workspaces.busy
        # Exercise startup before the owner's next activity poll, including a task
        # which finishes before that poll can observe its busy state.
        controller.workspaces.timer.stop()
        controller.load_virtual("quick", Scenario.CLEAN)
        assert controller.virtual_workspace is None
        assert controller.workspaces.current is normal
        assert Path(document["staging"]).is_dir()
        assert not normal.encoders.closed

        if outcome == "close":
            window.close()
            assert window.closing
            assert not controller.workspaces.closed
            release.set()
            qtbot.waitUntil(lambda: controller.workspaces.closed, timeout=10000)
            assert controller.virtual_workspace is None
            assert Path(document["staging"]).is_dir()
            assert Path(document["cleanup_source"]).exists()
        else:
            release.set()
            qtbot.waitUntil(lambda: controller.virtual_workspace is not None)
            assert controller.virtual_workspace is not None
            assert controller.virtual_workspace.album.key == "quick"
            virtual = controller.workspaces.current
            assert virtual.directory == (tmp_path / "virtual-workspace").resolve()
            assert virtual.encoders is not normal.encoders
            assert virtual.extractions is not normal.extractions
            assert virtual.encoders.snapshots() == ()
            assert not normal.encoders.closed
            if outcome == "complete":
                assert not Path(document["staging"]).exists()
                assert not Path(document["cleanup_source"]).exists()
                assert not normal.encoders.maintenance.pending()
            else:
                assert Path(document["staging"]).is_dir()
                assert Path(document["cleanup_source"]).exists()
                assert normal.encoders.maintenance.pending()[0][2]

        assert outputs == {path: path.read_bytes() for path in outputs}
    finally:
        release.set()
        window.close()
        qtbot.waitUntil(lambda: controller.workspaces.closed, timeout=10000)

    if outcome == "close":
        queue = EncodingQueue(database=tmp_path / "encoding.sqlite3")
        try:
            qtbot.waitUntil(lambda: not queue.busy)
            assert not queue.maintenance.pending()
            assert not Path(document["staging"]).exists()
            assert outputs == {path: path.read_bytes() for path in outputs}
        finally:
            queue.close()


@pytest.mark.process
def test_virtual_request_survives_a_cancelled_close_during_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot
) -> None:
    document = pending_cleanup(tmp_path)
    entered, release = Event(), Event()
    finish = QueueMaintenance.finish

    def delayed(self: QueueMaintenance, identifier: str) -> None:
        entered.set()
        if not release.wait(10):
            raise TimeoutError("Test did not release saved encoder cleanup")
        finish(self, identifier)

    monkeypatch.setattr(QueueMaintenance, "finish", delayed)
    source = tmp_path / "edited.wav"
    with wave.open(str(source), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(bytes.fromhex("01000200") * 1000)
    window = MainWindow(settings=Preferences(tmp_path / "current.cfg"))
    qtbot.addWidget(window)
    owner = window.controller
    observations = []

    def cancel_after_tick(*_args: object) -> QMessageBox.StandardButton:
        release.set()
        qtbot.waitUntil(lambda: not owner.workspaces.busy)
        qtbot.wait(150)
        observations.append(
            window.closing
            and owner._pending_virtual == ("quick", Scenario.CLEAN)
            and owner.virtual_workspace is None
            and not owner.workspaces.closed
        )
        return QMessageBox.StandardButton.Cancel

    try:
        qtbot.waitUntil(entered.is_set)
        normal = owner.workspaces.current
        editor = EditorWindow(source, parent=window)
        window.show()
        window.show_document_window(editor)
        qtbot.waitUntil(lambda: editor.document is not None and not editor.busy)
        editor.select(10, 20)
        action(editor, "Delete").trigger()
        owner.load_virtual("quick", Scenario.CLEAN)
        assert owner.virtual_workspace is None
        monkeypatch.setattr(QMessageBox, "question", cancel_after_tick)
        window.close()

        assert observations == [True]
        assert not window.closing and window.isVisible() and editor.isVisible()
        qtbot.waitUntil(lambda: owner.virtual_workspace is not None)
        assert owner.virtual_workspace is not None
        assert owner.virtual_workspace.album.key == "quick"
        assert owner.workspaces.current is not normal
        assert not normal.encoders.closed
        assert owner._pending_virtual is None
        assert not owner._virtual_selection.isActive()
        assert not Path(document["staging"]).exists()
    finally:
        release.set()
        monkeypatch.setattr(
            QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
        )
        window.close()
        qtbot.waitUntil(lambda: owner.workspaces.closed, timeout=10000)


def test_pending_playback_handoff_uses_latest_virtual_choice(
    extraction_window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = extraction_window.controller
    callbacks: list[Callable[[], None]] = []
    released = False

    def handoff(action: Callable[[], None]) -> bool:
        if released:
            return False
        callbacks.append(action)
        return True

    workspace = SimpleNamespace(drive=owner.audio_drive, load_record=lambda: None)
    opened = Mock(return_value=workspace)
    delivered = Mock()
    monkeypatch.setattr(owner.playback, "handoff", handoff)
    monkeypatch.setattr("openaudiocopy.ui.controller.open_workspace", opened)
    monkeypatch.setattr(owner, "load_drive", delivered)

    owner.load_virtual("quick", Scenario.CLEAN)
    owner.load_virtual("horizons", Scenario.DAMAGED)
    assert len(callbacks) == 2
    opened.assert_not_called()
    released = True
    callbacks[0]()
    callbacks[1]()

    assert opened.call_count == 1
    assert opened.call_args.args[1].key == "horizons"
    assert opened.call_args.args[2] == Scenario.DAMAGED
    delivered.assert_called_once_with(workspace.drive, workspace=workspace, record=None)
    assert owner._pending_virtual is None
    assert not owner._virtual_selection.isActive()


@pytest.mark.parametrize("replacement", ["clear", "drive"])
def test_explicit_source_change_cancels_old_playback_continuation(
    extraction_window: MainWindow,
    monkeypatch: pytest.MonkeyPatch,
    replacement: str,
) -> None:
    owner = extraction_window.controller
    drive = owner.audio_drive
    assert drive is not None
    callbacks: list[Callable[[], None]] = []
    released = False

    def handoff(action: Callable[[], None]) -> bool:
        if released:
            return False
        callbacks.append(action)
        return True

    opened = Mock(side_effect=AssertionError("Superseded virtual source opened"))
    monkeypatch.setattr(owner.playback, "handoff", handoff)
    monkeypatch.setattr("openaudiocopy.ui.controller.open_workspace", opened)
    owner.load_virtual("quick", Scenario.CLEAN)
    assert len(callbacks) == 1
    released = True
    if replacement == "clear":
        owner.clear_disc()
    else:
        owner.load_drive(drive)
    callbacks[0]()

    opened.assert_not_called()
    assert owner._pending_virtual is None
    assert not owner._virtual_selection.isActive()
    assert owner.audio_drive is (None if replacement == "clear" else drive)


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
