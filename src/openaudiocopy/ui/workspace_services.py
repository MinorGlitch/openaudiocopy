"""Own workspace queues and extraction catalogs through selection and shutdown."""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.application.track_numbering import TrackNumbering
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.ui.engine_bridge import EngineBridge
from openaudiocopy.ui.task_runner import TaskResult, TaskRunner


@dataclass(frozen=True, slots=True)
class Workspace:
    directory: Path
    encoders: EncodingQueue
    extractions: ExtractionTasks
    numbering: TrackNumbering


class WorkspaceServices(QObject):
    changed = Signal()
    notice = Signal(str)

    def __init__(self, engine: EngineBridge, parent: QObject) -> None:
        super().__init__(parent)
        self.engine = engine
        self._workspaces: dict[Path, Workspace] = {}
        self._current: Workspace | None = None
        self._maintenance: list[Workspace] = []
        self._reconciling: Workspace | None = None
        self._closing = False
        self.closed = False
        self._was_busy = False

        self.runner = TaskRunner(self)
        self.runner.completed.connect(self._reconciled)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._poll)
        self.engine.activity_changed.connect(self._engine_changed)
        self.timer.start()

    @property
    def current(self) -> Workspace:
        if self._current is None:
            raise RuntimeError("No workspace is selected")
        return self._current

    @property
    def busy(self) -> bool:
        return (
            self.engine.busy
            or self.runner.busy
            or any(workspace.encoders.busy for workspace in self._workspaces.values())
        )

    def select(self, directory: Path) -> Workspace:
        if self._closing or self.closed:
            raise RuntimeError("Workspace services are closing")
        directory = directory.resolve()
        if self.busy:
            raise RuntimeError("Wait for workspace work to finish before switching")
        if directory not in self._workspaces:
            encoders = EncodingQueue(database=directory / "encoding.sqlite3")
            try:
                extractions = ExtractionTasks(directory)
            except BaseException:
                encoders.close()
                raise
            self._workspaces[directory] = Workspace(
                directory=directory,
                encoders=encoders,
                extractions=extractions,
                numbering=TrackNumbering(directory / "track-numbering.json"),
            )
            self._report_set_aside(self._workspaces[directory])
        workspace = self._workspaces[directory]
        self._current = workspace
        if (
            workspace.extractions.store.has_pending()
            and workspace not in self._maintenance
        ):
            self._maintenance.append(workspace)
        if workspace.encoders.snapshots() or workspace.encoders.interrupted_batches():
            self.notice.emit(
                "Saved encoding work is available in "
                "OAC → Compression Queue Control Center."
            )
        # Startup may select a virtual workspace before entering the event loop.
        # Reconcile only after that selection, without starting any drive reads.
        QTimer.singleShot(0, self, self._poll)
        return workspace

    def _report_set_aside(self, workspace: Workspace) -> None:
        """Say which saved catalogs another version wrote and were replaced."""
        set_aside = [
            path
            for path in (
                workspace.extractions.store.set_aside,
                workspace.extractions.publications.set_aside,
                workspace.encoders.store.set_aside,
            )
            if path is not None
        ]
        if set_aside:
            names = ", ".join(path.name for path in set_aside)
            self.notice.emit(
                "Saved work from another version of OpenAudioCopy cannot be used "
                f"and was set aside in {workspace.directory}: {names}. "
                "Working files it refers to were left where they are."
            )

    def _engine_changed(self) -> None:
        self._poll(force=True)

    def _poll(self, *, force: bool = False) -> None:
        if self.closed:
            return
        if not self._closing and self._maintenance and not self.busy:
            workspace = self._maintenance.pop(0)
            self._reconciling = workspace
            self.runner.start(lambda cancel: workspace.extractions.reconcile(cancel))
        busy = self.busy
        if force or busy != self._was_busy:
            self._was_busy = busy
            self.changed.emit()

    def _reconciled(self, result: TaskResult) -> None:
        workspace = self._reconciling
        self._reconciling = None
        if self._closing:
            return
        if workspace is self._current:
            if result.error:
                self.notice.emit(result.error)
            elif workspace is not None and workspace.extractions.store.has_pending():
                self.notice.emit(
                    "Unfinished extractions are available in Tools → Saved Extractions."
                )
        self._poll()

    def shutdown(self) -> bool:
        if self.closed:
            return True
        self._closing = True
        self._maintenance.clear()
        self.runner.cancel()
        self.engine.cancel()
        for workspace in self._workspaces.values():
            workspace.encoders.suspend()
        if self.busy:
            return False

        self.timer.stop()
        for workspace in self._workspaces.values():
            workspace.extractions.close()
            workspace.encoders.close()
        self.closed = True
        return True
