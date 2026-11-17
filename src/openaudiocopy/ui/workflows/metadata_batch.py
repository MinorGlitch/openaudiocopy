"""Saved metadata queries, cancellable processing and shared result review."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.library_layout import lookup_layout
from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.application.metadata_artwork import MetadataArtwork
from openaudiocopy.application.metadata_batch import (
    ReviewedMetadataService,
    run_lookups,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.lookups import LookupState, LookupStore, SavedLookup
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.query import LibraryRow
from openaudiocopy.library.repository import Library
from openaudiocopy.metadata.models import LookupResult
from openaudiocopy.metadata.providers import provider_info
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult
from openaudiocopy.ui.widgets.metadata_source import populate_sources

from .metadata import MetadataDialog

_LABELS = {
    LookupState.PENDING: "Waiting",
    LookupState.READY: "Ready to review",
    LookupState.ABSENT: "No results",
    LookupState.ERROR: "Needs attention",
    LookupState.APPLIED: "Applied",
}


class MetadataBatchDialog(TaskDialog):
    progress = Signal(str)
    account_requested = Signal()

    def __init__(
        self,
        library_path: Path,
        services: dict[str, MetadataService],
        artwork: MetadataArtwork,
        parent: QWidget,
        *,
        selected: tuple[LibraryRow, ...] = (),
        provider: str = "musicbrainz",
        offline: bool = False,
    ) -> None:
        super().__init__(parent)
        self.path, self.services, self.artwork = library_path, services, artwork
        self.store: LookupStore | None = None
        self.selected = selected
        self.jobs: tuple[SavedLookup, ...] = ()
        self.offset = 0
        self.count = 0
        self._action = ""
        self._review: MetadataDialog | None = None
        self._review_job: SavedLookup | None = None
        self._closed = False
        self.setWindowTitle("Batch Metadata Queries")
        self.resize(950, 550)

        self.provider = QComboBox()
        populate_sources(
            self.provider, provider if provider != "local" else "musicbrainz"
        )
        self.provider.removeItem(self.provider.findData("local"))
        self.add = QPushButton(f"Queue {len(selected)} selected disc(s)")
        self.add.setVisible(bool(selected))
        self.provider.setVisible(bool(selected))
        self.offline = QCheckBox("Work offline")
        self.offline.setChecked(offline)
        self.account = QPushButton("Sign in to GD3…")
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["Artist", "Album", "Provider", "Status", "Details"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.table.horizontalHeader().setSectionResizeMode(
            4, QHeaderView.ResizeMode.Stretch
        )
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.run = QPushButton("Run pending")
        self.stop = QPushButton("Stop")
        self.review = QPushButton("Review…")
        self.retry = QPushButton("Retry selected")
        self.remove = QPushButton("Remove selected")
        self.previous = QPushButton("Previous")
        self.next = QPushButton("Next")
        close = QPushButton("Close")

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(self.provider)
        top.addWidget(self.add)
        top.addStretch()
        top.addWidget(self.offline)
        top.addWidget(self.account)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        paging = QHBoxLayout()
        paging.addWidget(self.status, 1)
        paging.addWidget(self.previous)
        paging.addWidget(self.next)
        layout.addLayout(paging)
        controls = QHBoxLayout()
        controls.addWidget(self.retry)
        controls.addWidget(self.remove)
        controls.addStretch()
        for button in (self.run, self.stop, self.review, close):
            controls.addWidget(button)
        layout.addLayout(controls)

        self.progress.connect(self.status.setText, Qt.ConnectionType.QueuedConnection)
        self.add.clicked.connect(self._enqueue)
        self.run.clicked.connect(self._process)
        self.stop.clicked.connect(self.runner.cancel)
        self.review.clicked.connect(self._open_review)
        self.table.itemDoubleClicked.connect(lambda _item: self._open_review())
        self.table.itemSelectionChanged.connect(self._controls)
        self.retry.clicked.connect(lambda: self._edit_queue(retry=True))
        self.remove.clicked.connect(lambda: self._edit_queue(retry=False))
        self.previous.clicked.connect(lambda: self._page(-200))
        self.next.clicked.connect(lambda: self._page(200))
        self.account.clicked.connect(self.account_requested.emit)
        close.clicked.connect(self.reject)
        self._load()

    @property
    def busy(self) -> bool:
        return super().busy or (self._review is not None and self._review.busy)

    def selection(self) -> tuple[SavedLookup, ...]:
        return tuple(
            self.jobs[i.row()]
            for i in self.table.selectionModel().selectedRows()
            if i.row() < len(self.jobs)
        )

    def _controls(self) -> None:
        idle = not self.busy and not self._closed and self._review is None
        selected = self.selection()
        for widget in (self.add, self.provider, self.offline, self.account):
            widget.setEnabled(idle)
        self.run.setEnabled(idle and self.count > 0)
        self.stop.setEnabled(self.runner.busy and self._action == "run")
        self.review.setEnabled(
            idle and len(selected) == 1 and selected[0].state == LookupState.READY
        )
        self.retry.setEnabled(idle and bool(selected))
        self.remove.setEnabled(idle and bool(selected))
        self.previous.setEnabled(idle and self.offset > 0)
        self.next.setEnabled(idle and self.offset + 200 < self.count)

    def _request(
        self, action: str, operation: Callable[[CancellationToken], object]
    ) -> None:
        if self.busy or self._closed or self._review is not None:
            return
        self._action = action
        self.runner.start(operation)
        self._controls()

    def _load(self) -> None:
        if self._closing or self._closed:
            return
        store, path, offset = self.store, self.path, self.offset

        def load(
            cancel: CancellationToken,
        ) -> tuple[LookupStore, tuple[SavedLookup, ...], int]:
            cancel.check()
            current = store or LookupStore(Library(path))
            jobs, count = current.list(offset=offset)
            if not jobs and offset and count:
                jobs, count = current.list(offset=max(0, (count - 1) // 200 * 200))
            cancel.check()
            return current, jobs, count

        self._request("list", load)

    def _page(self, step: int) -> None:
        self.offset = max(0, self.offset + step)
        self._load()

    def _enqueue(self) -> None:
        store = self.store
        if store is not None:
            selected, provider = self.selected, self.provider.currentData()
            self._request(
                "enqueue", lambda cancel: store.enqueue(selected, provider, cancel)
            )

    def _process(self) -> None:
        store = self.store
        if store is not None:
            mode = FetchMode.OFFLINE if self.offline.isChecked() else FetchMode.ONLINE
            services = dict(self.services)
            report = self.progress.emit
            self._request(
                "run",
                lambda cancel: run_lookups(store, services, cancel, report, mode=mode),
            )

    def _edit_queue(self, *, retry: bool) -> None:
        selected, store = self.selection(), self.store
        if not selected or store is None:
            return
        if retry:
            self._request("edit", lambda cancel: store.retry(selected, cancel))
        else:
            ids = tuple(job.identifier for job in selected)
            self._request("edit", lambda cancel: store.remove(ids, cancel))

    def _open_review(self) -> None:
        if self.busy or self._closing or self._closed or self._review is not None:
            return
        selected, store = self.selection(), self.store
        if (
            len(selected) != 1
            or selected[0].state != LookupState.READY
            or store is None
        ):
            return
        self._review_job = job = selected[0]

        def prepare(
            cancel: CancellationToken,
        ) -> tuple[DiscRecord, LookupResult, DiscLayout]:
            current, lookup = store.review(job)
            layout = lookup_layout(current)
            cancel.check()
            return current, lookup, layout

        self._request("review", prepare)

    def task_finished(self, result: TaskResult) -> None:
        if result.error:
            self.status.setText(result.error)
        elif result.cancelled:
            self.status.setText("Stopped. Pending queries are saved.")
            if self._action != "list":
                self._load()
        elif self._action == "list":
            assert isinstance(result.value, tuple)
            self.store, self.jobs, self.count = result.value
            self.offset = min(self.offset, max(0, (self.count - 1) // 200 * 200))
            self.table.setRowCount(0)
            self.table.setRowCount(len(self.jobs))
            for index, job in enumerate(self.jobs):
                values = (
                    job.artist,
                    job.title,
                    provider_info(job.provider).name,
                    _LABELS[job.state],
                    job.message,
                )
                for column, text in enumerate(values):
                    self.table.setItem(index, column, QTableWidgetItem(text))
            noun = "query" if self.count == 1 else "queries"
            self.status.setText(f"{self.count} saved {noun}")
            if self.jobs:
                self.table.selectRow(0)
        elif self._action == "review" and not result.cancelled:
            assert isinstance(result.value, tuple)
            current, lookup, layout = result.value
            assert isinstance(current, DiscRecord) and isinstance(lookup, LookupResult)
            job, store = self._review_job, self.store
            assert job is not None and store is not None
            service = self.services[job.provider]
            dialog = MetadataDialog(
                layout,
                current,
                ReviewedMetadataService(service, store, job),
                self.artwork,
                self,
                source_id=job.provider,
                can_apply=lambda: not self._closing and not self._closed,
                offline=self.offline.isChecked(),
            )
            self._review = dialog
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.finished.connect(self._review_finished)
            dialog.account_requested.connect(self.account_requested.emit)
            dialog.show()
            dialog.show_lookup(lookup)
        else:
            self._load()
        self._controls()

    def _review_finished(self, _result: int) -> None:
        self._review = None
        if self._closing:
            super().reject()
        else:
            self._load()

    def reject(self) -> None:
        if self._review is not None:
            self._closing = True
            self._review.reject()
        else:
            super().reject()

    def done(self, result: int) -> None:
        self._closed = True
        super().done(result)
