"""Album selection, verification results and reviewed repairs for saved rips."""

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.application.rips.repair import RipRepair
from openaudiocopy.application.rips.report import report_text, save_report
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.formats import audio_filter
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.editor.progress import WorkerProgress
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class TrackSetDialog(QDialog):
    def __init__(self, paths: tuple[Path, ...], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Confirm album layout")
        self.resize(580, 420)
        self.files = QListWidget()
        self.files.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        for path in paths:
            item = QListWidgetItem(path.name, self.files)
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            item.setToolTip(str(path))
        self.confirm = QCheckBox(
            "Complete album in this order; gaps appended to the previous track"
        )
        self.first = QSpinBox()
        self.first.setRange(0, 449999)
        self.first.setSuffix(" sectors")
        self.first.setToolTip(
            "Original first-track LBA. "
            "Use the disc TOC or a CUE sheet if it is unknown."
        )
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        okay = buttons.button(QDialogButtonBox.StandardButton.Ok)
        assert okay is not None
        okay.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.confirm.toggled.connect(okay.setEnabled)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Track order · drag to rearrange"))
        layout.addWidget(self.files, 1)
        row = QHBoxLayout()
        row.addWidget(QLabel("First track starts at"))
        row.addWidget(self.first)
        row.addStretch()
        layout.addLayout(row)
        layout.addWidget(self.confirm)
        layout.addWidget(buttons)

    def request(self) -> RipInput:
        paths = tuple(
            Path(self.files.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self.files.count())
        )
        return RipInput(
            paths,
            tracks_confirmed=self.confirm.isChecked(),
            first_sector=self.first.value(),
        )


class VerifyRipsDialog(TaskDialog):
    def __init__(
        self,
        service: RipService,
        parent: QWidget | None = None,
        *,
        offline: bool = False,
        demo_create: Callable[[CancellationToken], RipInput] | None = None,
        workspace: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.workspace = workspace
        self.setWindowFlag(Qt.WindowType.Window)
        self.proposal: tuple[str, RipRepair] | None = None
        self.setWindowTitle("Verify Saved Rips")
        self.resize(900, 610)
        self.add_cue = QPushButton("Add CUE sheets…")
        self.add_tracks = QPushButton("Add track files…")
        self.encoding = QComboBox()
        self.encoding.addItem("CUE: Unicode", "auto")
        self.encoding.addItem("CUE: Western European", "cp1252")
        self.offline = QCheckBox("Work offline")
        self.offline.setChecked(offline)
        self.demo = QPushButton("Add virtual rip")
        self.demo.setVisible(demo_create is not None)
        self.demo_create = demo_create

        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setHeaderLabels(("Album", "Job", "AccurateRip", "CTDB"))
        self.table.setColumnWidth(0, 330)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.reference = QComboBox()
        # The list is filled after the window opens, so size it for its entries.
        self.reference.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.reference.setMinimumContentsLength(
            len("Reference 0000000 · confidence 000")
        )
        self.assess_button = QPushButton("Check repair")
        self.apply_button = QPushButton("Repair and replace")
        self.apply_button.hide()
        self.review = QLabel()
        self.verify_button = QPushButton("Verify / resume")
        self.all_button = QPushButton("Verify queued albums")
        self.save_button = QPushButton("Save report…")
        self.remove_button = QPushButton("Remove")
        self.cancel_button = QPushButton("Cancel")
        self.close_button = QPushButton("Close")
        self.progress = QProgressBar()
        self.progress.hide()
        self.status = QLabel()
        self.status.setFixedHeight(self.status.fontMetrics().height() * 2)
        self.status.setWordWrap(True)

        layout = QVBoxLayout(self)
        inputs = QHBoxLayout()
        for widget in (
            self.add_cue,
            self.add_tracks,
            self.demo,
            self.encoding,
            self.offline,
        ):
            inputs.addWidget(widget)
        layout.addLayout(inputs)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.details, 1)
        repairs = QHBoxLayout()
        repairs.addWidget(self.reference)
        repairs.addWidget(self.assess_button)
        repairs.addWidget(self.review, 1)
        repairs.addWidget(self.apply_button)
        layout.addLayout(repairs)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        for button in (
            self.verify_button,
            self.all_button,
            self.save_button,
            self.remove_button,
            self.cancel_button,
            self.close_button,
        ):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.worker_progress = WorkerProgress(self, self._progress)

        self.add_cue.clicked.connect(self.choose_cues)
        self.add_tracks.clicked.connect(self.choose_tracks)
        self.demo.clicked.connect(self.add_demo)
        self.verify_button.clicked.connect(self.verify)
        self.all_button.clicked.connect(self.verify_all)
        self.assess_button.clicked.connect(self.assess)
        self.apply_button.clicked.connect(self.apply)
        self.reference.currentIndexChanged.connect(self.clear_proposal)
        self.save_button.clicked.connect(self.save)
        self.remove_button.clicked.connect(self.remove)
        self.cancel_button.clicked.connect(self.runner.cancel)
        self.close_button.clicked.connect(self.reject)
        self.table.currentItemChanged.connect(self.selection_changed)
        self.finished.connect(lambda _: self.service.store.close())
        self.refresh()

    def mode(self) -> FetchMode:
        return FetchMode.OFFLINE if self.offline.isChecked() else FetchMode.ONLINE

    def selected(self) -> str | None:
        item = self.table.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None

    def refresh(self) -> None:
        selected = self.selected()
        self.table.blockSignals(True)
        self.table.clear()
        for record in self.service.store.summaries():
            item = QTreeWidgetItem(
                self.table,
                (record["name"], record["status"], record["ar"], record["ctdb"]),
            )
            item.setData(0, Qt.ItemDataRole.UserRole, record["id"])
            if record["id"] == selected:
                self.table.setCurrentItem(item)
        if self.table.currentItem() is None and self.table.topLevelItemCount():
            first = self.table.topLevelItem(0)
            assert first is not None
            self.table.setCurrentItem(first)
        self.table.blockSignals(False)
        self.selection_changed()
        self._enable()

    def _enable(self) -> None:
        selected = self.selected() is not None
        for widget in (
            self.add_cue,
            self.add_tracks,
            self.demo,
            self.encoding,
            self.offline,
            self.table,
            self.reference,
            self.all_button,
        ):
            widget.setEnabled(not self.busy)
        self.verify_button.setEnabled(not self.busy and selected)
        self.remove_button.setEnabled(not self.busy and selected)
        self.save_button.setEnabled(
            not self.busy and selected and bool(self.details.toPlainText())
        )
        self.assess_button.setEnabled(not self.busy and self.reference.count() > 0)
        self.apply_button.setEnabled(not self.busy and self.proposal is not None)
        self.cancel_button.setEnabled(self.busy)
        self.progress.setVisible(self.busy)

    def clear_proposal(self) -> None:
        self.proposal = None
        self.apply_button.hide()
        self.review.clear()

    def selection_changed(self) -> None:
        self.clear_proposal()
        self.reference.clear()
        identifier = self.selected()
        self.details.clear()
        if identifier is not None:
            record = self.service.store.record(identifier)
            self.status.setText(record["error"])
            if record["report"]:
                self.details.setPlainText(report_text(record["report"]))
            if record["status"] == "Checked":
                for reference in record.get("references", ()):
                    self.reference.addItem(
                        f"Reference {reference['id']} · "
                        f"confidence {reference['confidence']}",
                        reference["id"],
                    )
        self._enable()

    def _start(self, operation: Callable[[CancellationToken], object]) -> None:
        self.status.clear()
        self.worker_progress.start()
        self.runner.start(operation)
        self._enable()

    def choose_cues(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Choose CUE sheets", "", "CUE sheets (*.cue)"
        )
        for path in paths:
            try:
                self.service.store.add(
                    RipInput((Path(path),), cue_encoding=self.encoding.currentData())
                )
            except (OSError, ValueError) as error:
                self.refresh()
                self.status.setText(str(error))
                return
        self.refresh()

    def choose_tracks(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Choose all album tracks", "", audio_filter(lossless=True)
        )
        if not paths:
            return
        if len(paths) > 99:
            self.status.setText("Choose no more than 99 tracks for one album")
            return
        dialog = TrackSetDialog(tuple(Path(p) for p in paths), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                self.service.store.add(dialog.request())
            except (OSError, ValueError) as error:
                self.status.setText(str(error))
                return
            self.refresh()

    def add_demo(self) -> None:
        create = self.demo_create
        if create is not None:
            self._start(create)

    def verify(self) -> None:
        identifier, mode = self.selected(), self.mode()
        self.clear_proposal()
        if identifier:
            self._start(
                lambda cancel: self.service.check(
                    identifier, mode, cancel, self.worker_progress.report
                )
            )

    def verify_all(self) -> None:
        identifiers = tuple(
            r["id"]
            for r in self.service.store.summaries()
            if r["status"] not in ("Checked", "Repaired")
        )
        mode = self.mode()
        self.clear_proposal()
        self._start(
            lambda cancel: self.service.check_many(
                identifiers, mode, cancel, self.worker_progress.report
            )
        )

    def assess(self) -> None:
        identifier, entry, mode = (
            self.selected(),
            self.reference.currentData(),
            self.mode(),
        )
        if identifier and isinstance(entry, int):
            self._start(
                lambda cancel: self.service.assess(
                    identifier, entry, mode, cancel, self.worker_progress.report
                )
            )

    def apply(self) -> None:
        proposal, mode = self.proposal, self.mode()
        if proposal is not None:
            identifier, repair = proposal
            self.clear_proposal()
            self._start(
                lambda cancel: self.service.apply(
                    identifier, repair, mode, cancel, self.worker_progress.report
                )
            )

    def remove(self) -> None:
        identifier = self.selected()
        if identifier:
            self._start(lambda cancel: self.service.store.remove(identifier, cancel))

    def save(self) -> None:
        identifier = self.selected()
        if identifier is None:
            return
        report = self.service.store.record(identifier)["report"]
        if report is None:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save verification report",
            "verification.txt",
            "Text (*.txt);;JSON (*.json)",
        )
        if path:
            self._start(lambda cancel: save_report(Path(path), report, cancel))

    def _progress(self, text: str, done: int, total: int) -> None:
        self.status.setText(text)
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    def task_finished(self, result: TaskResult) -> None:
        self.worker_progress.stop()
        if isinstance(result.value, RipInput):
            self.service.store.add(result.value)
        self.refresh()
        if result.error or result.cancelled:
            self.status.setText(result.error or "Cancelled")
        elif isinstance(result.value, RipRepair):
            identifier = self.selected()
            if identifier is not None:
                self.proposal = identifier, result.value
                frames = len({c.word // 2 for c in result.value.repair.corrections})
                noun = "stereo frame" if frames == 1 else "stereo frames"
                self.review.setText(f"{frames} {noun} to correct")
                self.apply_button.show()
        self._enable()


def show_verify_rips(controller: WindowController) -> None:
    window = controller.window
    if window.closing or window.active_dialog is not None:
        return
    root = controller.persistence.library_location().parent
    for document in window.document_windows:
        if isinstance(document, VerifyRipsDialog) and document.workspace == root:
            document.show()
            document.raise_()
            document.activateWindow()
            return
    store = RipStore(root / "saved-rips.sqlite3")
    service = RipService(store, controller.resources)
    demo_create = None
    workspace = controller.virtual_workspace
    if workspace is not None:
        from openaudiocopy.demo.rips import create_rip

        def demo_create(cancel: CancellationToken) -> RipInput:
            return create_rip(workspace.album, root / "saved-rip-examples", cancel)

    dialog = VerifyRipsDialog(
        service,
        window,
        offline=workspace is not None
        or not controller.settings.get("verification/online"),
        demo_create=demo_create,
        workspace=root,
    )
    if store.jobs.set_aside is not None:
        dialog.status.setText(
            "The list saved by another version of OpenAudioCopy cannot be used "
            f"and was set aside as {store.jobs.set_aside.name}. "
            "Add the albums again; their audio files are unchanged."
        )
    window.show_document_window(dialog)
