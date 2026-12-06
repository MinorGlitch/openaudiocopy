"""Review TAO gap candidates without changing the source image or loaded disc."""

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.tao_images import (
    TaoProgress,
    TaoResult,
    TaoReview,
    inspect_tao,
    remove_tao_gaps,
    selected_removals,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.tao_images import write_tao_example
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


def _time(frames: int) -> str:
    minutes, rest = divmod(frames, 44_100 * 60)
    return f"{minutes:02d}:{rest / 44_100:06.3f}"


class TaoImagesDialog(TaskDialog):
    progressed = Signal(object)

    def __init__(
        self, parent: QWidget | None = None, *, demo_directory: Path | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Remove TAO Gaps")
        self.resize(840, 470)
        self.review: TaoReview | None = None
        self.demo_directory = demo_directory
        self.cue: Path | None = None
        self._dismissed = False

        self.open_button = QPushButton("Open CUE…")
        self.example_button = QPushButton("Open example")
        self.example_button.setVisible(demo_directory is not None)
        self.encoding = QComboBox()
        self.encoding.addItem("Unicode (automatic)", "auto")
        self.encoding.addItem("Windows-1252", "cp1252")
        self.source = QLabel("Choose a CUE sheet for one WAV image.")
        self.source.setWordWrap(True)
        self.description = QLabel(
            "Digital silence in both channels. Select only gaps you want to remove."
        )
        self.description.setWordWrap(True)
        self.candidates = QTreeWidget()
        self.candidates.setHeaderLabels(
            ("Track", "Track boundary", "Silence found", "To remove", "Result")
        )
        self.candidates.setRootIsDecorated(False)
        self.counts = QLabel("")
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.save_button = buttons.addButton(
            "Save corrected image…", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.save_button.setEnabled(False)
        self.cancel_button = buttons.addButton(
            "Cancel operation", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.cancel_button.hide()

        self.open_controls = QWidget()
        top = QHBoxLayout(self.open_controls)
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.open_button)
        top.addWidget(self.example_button)
        top.addStretch(1)
        top.addWidget(QLabel("CUE text"))
        top.addWidget(self.encoding)
        layout = QVBoxLayout(self)
        layout.addWidget(self.open_controls)
        layout.addWidget(self.source)
        layout.addWidget(self.description)
        layout.addWidget(self.candidates, 1)
        layout.addWidget(self.counts)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(buttons)

        self.open_button.clicked.connect(self.choose_cue)
        self.example_button.clicked.connect(self.open_example)
        self.encoding.currentIndexChanged.connect(self.scan)
        self.candidates.itemChanged.connect(self.selection_changed)
        self.save_button.clicked.connect(self.save)
        self.cancel_button.clicked.connect(self.runner.cancel)
        buttons.rejected.connect(self.reject)
        self.progressed.connect(self.update_progress)

    def done(self, result: int) -> None:
        if self.busy:
            self.reject()
            return
        self._dismissed = True
        super().done(result)

    def _controls(self, enabled: bool) -> None:
        for widget in (
            self.open_button,
            self.example_button,
            self.encoding,
            self.candidates,
        ):
            widget.setEnabled(enabled)
        self.open_controls.setVisible(enabled)
        self.description.setVisible(enabled)
        self.candidates.setVisible(enabled)
        self.counts.setVisible(enabled)
        self.save_button.setVisible(enabled)
        self.progress.setVisible(not enabled)
        self.resize(840, 470 if enabled else 170)
        self.cancel_button.setVisible(not enabled)
        self.save_button.setEnabled(False)

    def choose_cue(self) -> None:
        name, _ = QFileDialog.getOpenFileName(
            self, "Select image CUE sheet", "", "CUE sheets (*.cue)"
        )
        if name and not self._closing and not self._dismissed:
            self.cue = Path(name)
            self.scan()

    def scan(self) -> None:
        if self.busy or self._closing or self._dismissed or self.cue is None:
            return
        self.review = None
        self.candidates.clear()
        self.counts.clear()
        self.status.setText("Scanning image…")
        self._controls(False)
        cue = self.cue
        encoding = str(self.encoding.currentData())
        self.runner.start(
            lambda cancel: inspect_tao(
                cue, cancel, self.progressed.emit, encoding=encoding
            )
        )

    def open_example(self) -> None:
        if self.busy or self.demo_directory is None:
            return
        root = self.demo_directory
        self.review = None
        self.candidates.clear()
        self.counts.clear()
        self._controls(False)
        self.status.setText("Preparing example…")

        def prepare(cancel: CancellationToken) -> TaoReview:
            root.mkdir(parents=True, exist_ok=True)
            directory = Path(tempfile.mkdtemp(prefix="tao-", dir=root))
            cue = write_tao_example(directory, cancel)
            return inspect_tao(cue, cancel, self.progressed.emit)

        self.runner.start(prepare)

    def selected_tracks(self) -> tuple[int, ...]:
        selected = []
        for row in range(self.candidates.topLevelItemCount()):
            item = self.candidates.topLevelItem(row)
            if item is not None and item.checkState(0) == Qt.CheckState.Checked:
                selected.append(int(item.data(0, Qt.ItemDataRole.UserRole)))
        return tuple(selected)

    def selection_changed(self) -> None:
        self.save_button.setEnabled(False)
        if self.review is None or self.busy:
            return
        before = self.review.source.frames
        tracks = self.selected_tracks()
        removed = 0
        if tracks:
            try:
                removed = sum(r.frames for r in selected_removals(self.review, tracks))
            except ValueError as error:
                self.status.setText(str(error))
                return
            self.save_button.setEnabled(True)
        self.counts.setText(
            f"Before: {_time(before)} · {before:,} samples    "
            f"After: {_time(before - removed)} · {before - removed:,} samples"
        )
        self.status.setText("\n".join(self.review.warnings))

    def save(self) -> None:
        if self.review is None or self.busy:
            return
        review = self.review
        tracks = self.selected_tracks()
        selected = QFileDialog.getExistingDirectory(
            self, "Save corrected image", str(review.cue.parent)
        )
        if not selected or self._closing or self._dismissed:
            return
        destination = Path(selected)
        self.committing = True
        self._controls(False)
        self.status.setText("Removing selected gaps…")
        self.runner.start(
            lambda cancel: remove_tao_gaps(
                review, tracks, destination, cancel, self.progressed.emit
            )
        )

    def update_progress(self, value: TaoProgress) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(value.done * 100 // max(1, value.total))
        self.status.setText(value.stage + "…")

    def task_finished(self, result: TaskResult) -> None:
        self.committing = False
        self._controls(True)
        if result.error or result.cancelled:
            self.selection_changed()
            self.status.setText(result.error or "Cancelled")
        elif isinstance(result.value, TaoReview):
            self.review = result.value
            self.cue = self.review.cue
            self.source.setText(self.review.source.path.name)
            self.source.setToolTip(str(self.review.source.path))
            for choice in self.review.candidates:
                silence = choice.silence
                removed = choice.removal.frames if choice.removal is not None else 0
                item = QTreeWidgetItem(
                    (
                        f"Track {choice.track:02d}",
                        _time(choice.boundary),
                        f"{_time(silence.start)} – {_time(silence.end)}"
                        if silence is not None
                        else "—",
                        f"{removed / 44_100:.3f} s · {removed // 588} sectors"
                        if removed
                        else "—",
                        choice.reason,
                    )
                )
                item.setData(0, Qt.ItemDataRole.UserRole, choice.track)
                if choice.removal is not None:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(0, Qt.CheckState.Unchecked)
                self.candidates.addTopLevelItem(item)
            for column in range(self.candidates.columnCount()):
                self.candidates.resizeColumnToContents(column)
            self.selection_changed()
        elif isinstance(result.value, TaoResult):
            self.selection_changed()
            self.status.setText(
                "\n".join(
                    (
                        "Saved and checked: " + str(result.value.files[0]),
                        *result.value.notices,
                    )
                )
            )
        if self._closing:
            self.reject()


def show_tao_images(controller: WindowController) -> None:
    if controller.window.closing:
        return
    workspace = controller.virtual_workspace
    directory = (
        workspace.library_path.parent / "tao-images" if workspace is not None else None
    )
    controller.window.show_document_window(
        TaoImagesDialog(controller.window, demo_directory=directory)
    )
