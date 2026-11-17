"""Encoding progress and explicit recovery of retained work."""

from dataclasses import dataclass

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.encoding.model import TERMINAL, EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.ui.availability import PREVIEW_ONLY, mark_unimplemented


@dataclass(frozen=True)
class CompressionTask:
    filename: str
    path: str


class CompressionQueueDialog(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        tasks: tuple[CompressionTask, ...] = (),
        queue: EncodingQueue | None = None,
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Compression Queue Control Center")
        self.resize(600, 560)
        self.setMinimumWidth(540)
        self._tasks = list(tasks)
        self.queue = queue

        layout = QVBoxLayout(self)
        if queue is None:
            notice = QLabel("UI preview. No encoding tasks are running.")
            layout.addWidget(notice)

        self.task_list = QTreeWidget()
        self.task_list.setHeaderLabels(
            ["Filename", "Path"]
            if queue is None
            else ["Filename", "Path", "State", "Progress"]
        )
        self.task_list.setRootIsDecorated(False)
        self.task_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.task_list.header().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Interactive
        )
        self.task_list.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.task_list.setColumnWidth(0, 180)
        self.task_list.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.task_list, 1)

        self.sleep_tasks = QCheckBox("Make all compression tasks sleep")
        mark_unimplemented(self.sleep_tasks, PREVIEW_ONLY if queue is None else "")
        self.sleep_tasks.toggled.connect(self._sleep_changed)
        layout.addWidget(self.sleep_tasks)

        buttons = QHBoxLayout()
        self.delete_button = QPushButton("Delete Task(s)")
        mark_unimplemented(self.delete_button, PREVIEW_ONLY if queue is None else "")
        self.delete_button.setEnabled(False)
        self.delete_button.setToolTip(
            "Remove selected tasks and unused temporary audio. "
            "Original input files and published outputs are kept."
        )
        self.delete_button.clicked.connect(self.confirm_remove_selected)

        self.ok_button = QPushButton("OK")
        self.ok_button.clicked.connect(self.accept)
        buttons.addWidget(self.delete_button)
        self.retry_button = QPushButton("Resume")
        self.cancel_button = QPushButton("Cancel tasks")
        self.retry_button.setVisible(queue is not None)
        self.cancel_button.setVisible(queue is not None)
        self.retry_button.clicked.connect(self._retry)
        self.cancel_button.clicked.connect(self._cancel)
        buttons.addWidget(self.retry_button)
        buttons.addWidget(self.cancel_button)
        buttons.addStretch()
        buttons.addWidget(self.ok_button)
        layout.addLayout(buttons)
        self._refresh_tasks()
        if queue is not None:
            self.sleep_tasks.setText("Pause queued encodings")
            self.sleep_tasks.setChecked(queue.paused)
            self._timer = QTimer(self)
            self._timer.setInterval(200)
            self._timer.timeout.connect(self._refresh_tasks)

    @property
    def tasks(self) -> tuple[CompressionTask, ...]:
        return tuple(self._tasks)

    @property
    def sleeping(self) -> bool:
        return self.sleep_tasks.isChecked()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self.queue is not None and not self.queue.closed:
            self._timer.start()

    def hideEvent(self, event: QHideEvent) -> None:
        if self.queue is not None:
            self._timer.stop()
        super().hideEvent(event)

    def _refresh_tasks(self) -> None:
        if self.queue is not None and self.queue.closed:
            if hasattr(self, "_timer"):
                self._timer.stop()
            return
        if self.queue is not None:
            selected = self._selected_ids()
            self.task_list.blockSignals(True)
            self.task_list.clear()
            for snapshot in self.queue.snapshots():
                request = snapshot.request
                percent = (
                    snapshot.done_frames * 100 // max(1, request.source.digest.frames)
                )
                progress = (
                    f"{percent}%"
                    if snapshot.status
                    in (EncodingStatus.CHECKING, EncodingStatus.COMPLETE)
                    else "—"
                )
                item = QTreeWidgetItem(
                    [
                        request.destination.name,
                        str(request.destination.parent),
                        snapshot.status.value,
                        progress,
                    ]
                )
                item.setData(0, Qt.ItemDataRole.UserRole, snapshot.identifier)
                item.setToolTip(2, snapshot.error or request.identity.version)
                self.task_list.addTopLevelItem(item)
                item.setSelected(snapshot.identifier in selected)
            for identifier, directory, error in self.queue.maintenance.pending():
                item = QTreeWidgetItem(
                    [
                        directory.parent.name,
                        str(directory.parent),
                        "Cleanup needs attention" if error else "Finishing cleanup",
                        "—",
                    ]
                )
                key = "cleanup:" + identifier
                item.setData(0, Qt.ItemDataRole.UserRole, key)
                item.setToolTip(
                    2,
                    error
                    or "Encoding is complete; temporary audio cleanup is pending.",
                )
                self.task_list.addTopLevelItem(item)
                item.setSelected(key in selected)
            for identifier, directory, missing in self.queue.interrupted_batches():
                item = QTreeWidgetItem(
                    [
                        directory.name,
                        str(directory),
                        "Reading was interrupted",
                        f"{missing} files unfinished",
                    ]
                )
                item.setData(0, Qt.ItemDataRole.UserRole, "batch:" + identifier)
                item.setToolTip(
                    2,
                    "Partial reads cannot resume. "
                    "Complete encoding tasks are listed separately.",
                )
                self.task_list.addTopLevelItem(item)
                item.setSelected("batch:" + identifier in selected)
            self.task_list.blockSignals(False)
            self._selection_changed()
            return
        self.task_list.clear()

        for index, task in enumerate(self._tasks):
            item = QTreeWidgetItem([task.filename, task.path])
            item.setData(0, Qt.ItemDataRole.UserRole, index)
            self.task_list.addTopLevelItem(item)

        self._sleep_changed()
        self._selection_changed()

    def _selection_changed(self) -> None:
        if self.queue is not None:
            ids = self._selected_ids()
            batches = any(key.startswith("batch:") for key in ids)
            cleanup = any(key.startswith("cleanup:") for key in ids)
            selected = self.queue.snapshots(ids)
            has_album = any(
                s.request.preset.replay_gain == GainMode.ALBUM for s in selected
            )
            self.cancel_button.setText(
                "Cancel album batch" if has_album else "Cancel selected"
            )
            self.delete_button.setText(
                "Discard album batch" if has_album else "Delete Task(s)"
            )
            self.retry_button.setEnabled(
                bool(selected or cleanup)
                and not batches
                and all(
                    not s.in_extraction
                    and (
                        s.status
                        in (
                            EncodingStatus.FAILED,
                            EncodingStatus.CANCELLED,
                            EncodingStatus.WAITING_ALBUM,
                        )
                        or bool(s.error)
                    )
                    for s in selected
                )
            )
            self.cancel_button.setEnabled(
                any(
                    s.status not in TERMINAL or s.status == EncodingStatus.WAITING_ALBUM
                    for s in selected
                )
            )
            self.delete_button.setEnabled(
                bool(selected or batches)
                and not cleanup
                and all(s.status in TERMINAL and not s.in_extraction for s in selected)
            )
            return
        self.delete_button.setEnabled(bool(self.task_list.selectedItems()))

    def _sleep_changed(self) -> None:
        if self.queue is not None:
            self.queue.pause(self.sleep_tasks.isChecked())
            return
        state = "Sleeping (UI preview)" if self.sleeping else "Queued (UI preview)"

        for index in range(self.task_list.topLevelItemCount()):
            item = self.task_list.topLevelItem(index)

            if item is not None:
                item.setToolTip(0, state)
                item.setToolTip(1, state)

    def confirm_remove_selected(self) -> None:
        if not self.task_list.selectedItems():
            return

        answer = QMessageBox.question(
            self,
            "Delete Task(s)",
            (
                "Remove the selected tasks and any temporary audio "
                "that no remaining task needs? Repairs and ReplayGain albums "
                "are discarded as whole batches. "
                "Original inputs and published files are kept."
            )
            if self.queue is not None
            else "Only UI preview entries will be removed. No files will be deleted.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )

        if answer == QMessageBox.StandardButton.Yes:
            self.remove_selected()

    def remove_selected(self) -> None:
        if self.queue is not None:
            try:
                for identifier in self._selected_ids():
                    if identifier.startswith("batch:"):
                        self.queue.discard_batch(identifier.removeprefix("batch:"))
                    elif self.queue.snapshots((identifier,)):
                        self.queue.discard(identifier)
            except (ValueError, OSError) as error:
                QMessageBox.warning(self, "Cannot remove encoding task", str(error))
            self._refresh_tasks()
            return
        indexes = {
            item.data(0, Qt.ItemDataRole.UserRole)
            for item in self.task_list.selectedItems()
        }
        self._tasks = [
            task for index, task in enumerate(self._tasks) if index not in indexes
        ]
        self._refresh_tasks()

    def _selected_ids(self) -> tuple[str, ...]:
        return tuple(
            str(item.data(0, Qt.ItemDataRole.UserRole))
            for item in self.task_list.selectedItems()
        )

    def _retry(self) -> None:
        if self.queue is not None:
            try:
                for identifier in self._selected_ids():
                    if identifier.startswith("cleanup:"):
                        self.queue.retry_cleanup()
                        continue
                    snapshot = self.queue.snapshots((identifier,))[0]
                    accept_change = False
                    if snapshot.status == EncodingStatus.ENCODER_CHANGED:
                        answer = QMessageBox.question(
                            self,
                            "Encoder changed",
                            "Use the currently selected encoder for a new attempt? "
                            "The previous attempt's encoder identity remains recorded.",
                            QMessageBox.StandardButton.Yes
                            | QMessageBox.StandardButton.No,
                            QMessageBox.StandardButton.No,
                        )
                        if answer != QMessageBox.StandardButton.Yes:
                            continue
                        accept_change = True
                    self.queue.retry(identifier, accept_encoder_change=accept_change)
            except (ValueError, OSError) as error:
                QMessageBox.warning(self, "Cannot retry encoding", str(error))
            self._refresh_tasks()

    def _cancel(self) -> None:
        if self.queue is not None:
            self.queue.cancel(self._selected_ids())

    def done(self, result: int) -> None:
        if self.queue is not None:
            self._timer.stop()
        super().done(result)
