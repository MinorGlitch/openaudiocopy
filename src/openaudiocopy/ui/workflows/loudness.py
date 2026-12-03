"""Review loudness measurements before writing or removing ReplayGain tags."""

import math
from pathlib import Path
from typing import TYPE_CHECKING, cast

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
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

from openaudiocopy.application.loudness.scanning import ScanResult, scan_files
from openaudiocopy.application.loudness.tagging import (
    prepare_gain_tags,
    prepare_removal,
)
from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.model import TagResult
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.formats import audio_filter, format_for_path
from openaudiocopy.core.models.id3 import DEFAULT_ID3, Id3Settings
from openaudiocopy.preferences.id3 import id3_settings
from openaudiocopy.ui.editor.progress import WorkerProgress
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class LoudnessDialog(TaskDialog):
    def __init__(
        self,
        paths: tuple[Path, ...],
        parent: QWidget | None = None,
        *,
        cache_path: Path | None = None,
        id3: Id3Settings = DEFAULT_ID3,
    ) -> None:
        super().__init__(parent)
        # How new ID3 frames are written, from the ID3 Tag page.
        self.id3 = id3
        self.setWindowFlag(Qt.WindowType.Window)
        self.paths = paths
        self.cache_path = cache_path
        self.scan_result: ScanResult | None = None
        self.setWindowTitle("ReplayGain")
        self.resize(820, 480)

        self.album = QCheckBox("Treat these files as one album")
        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setHeaderLabels(
            ("File", "Loudness · LUFS", "Track gain · dB", "Peak · dBFS")
        )
        self.table.setColumnWidth(0, 330)
        for path in paths:
            QTreeWidgetItem(self.table, (path.name, "", "", ""))

        self.album_result = QLabel()
        self.progress = QProgressBar()
        self.progress.hide()
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.scan_button = QPushButton("Scan")
        self.write_button = QPushButton("Write tags")
        self.remove_button = QPushButton("Remove ReplayGain tags")
        self.cancel_button = QPushButton("Cancel")
        self.close_button = QPushButton("Close")

        buttons = QHBoxLayout()
        for button in (
            self.scan_button,
            self.write_button,
            self.remove_button,
            self.cancel_button,
            self.close_button,
        ):
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.album)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.album_result)
        layout.addWidget(self.progress)
        layout.addWidget(self.status)
        layout.addLayout(buttons)
        self.worker_progress = WorkerProgress(self, self._progress)

        self.scan_button.clicked.connect(self.scan)
        self.write_button.clicked.connect(self.write)
        self.remove_button.clicked.connect(self.remove)
        self.cancel_button.clicked.connect(self.runner.cancel)
        self.close_button.clicked.connect(self.reject)
        self.album.toggled.connect(self._group_changed)
        self._refresh()

    def _group_changed(self) -> None:
        self.scan_result = None
        self.album_result.clear()
        self._refresh()

    def _refresh(self) -> None:
        taggable = tuple(p for p in self.paths if format_for_path(p).tags)
        self.scan_button.setEnabled(not self.busy)
        self.write_button.setEnabled(
            not self.busy and self.scan_result is not None and bool(taggable)
        )
        self.remove_button.setEnabled(
            not self.busy and bool(taggable) and len(taggable) == len(self.paths)
        )
        self.album.setEnabled(not self.busy)
        self.cancel_button.setEnabled(self.busy)
        self.progress.setVisible(self.busy)

    def _progress(self, name: str, done: int, total: int) -> None:
        self.status.setText(name)
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(done)

    def scan(self) -> None:
        album = self.album.isChecked()
        self.scan_result = None
        self.worker_progress.start()
        cache = self.cache_path
        self.runner.start(
            lambda cancel: scan_files(
                self.paths,
                cancel,
                album=album,
                progress=self.worker_progress.report,
                cache_path=cache,
            )
        )
        self._refresh()

    def write(self) -> None:
        result = self.scan_result
        if result is None:
            return

        def work(cancel: CancellationToken) -> TagResult:
            plan = prepare_gain_tags(
                result, cancel, self.worker_progress.report, self.id3
            )
            return apply_changes(plan, cancel, self.worker_progress.report)

        self.worker_progress.start()
        self.runner.start(work)
        self._refresh()

    def remove(self) -> None:
        self.worker_progress.start()
        self.runner.start(
            lambda cancel: apply_changes(
                prepare_removal(self.paths, cancel, self.id3), cancel
            )
        )
        self._refresh()

    def task_finished(self, result: TaskResult) -> None:
        self.worker_progress.stop()
        if result.error or result.cancelled:
            self.status.setText(result.error or "Cancelled")
        elif isinstance(result.value, ScanResult):
            self.scan_result = result.value
            for index, file in enumerate(self.scan_result.files):
                item = self.table.topLevelItem(index)
                assert item is not None
                measurement = file.measurement
                item.setText(
                    1,
                    "Not measurable"
                    if measurement.lufs is None
                    else f"{measurement.lufs:.2f}",
                )
                item.setText(
                    2,
                    "—"
                    if measurement.gain_db is None
                    else f"{measurement.gain_db:+.2f}",
                )
                item.setText(
                    3,
                    "−∞"
                    if measurement.peak == 0
                    else f"{20 * math.log10(measurement.peak):.2f}",
                )
            album = self.scan_result.album
            self.album_result.setText(
                f"Album gain: {album.gain_db:+.2f} dB"
                if album and album.gain_db is not None
                else ""
            )
            self.status.setText("Scan complete")
        else:
            written = cast(TagResult, result.value)
            self.status.setText(
                written.error or written.cleanup_warning or written.status
            )
            self.scan_result = None
        self._refresh()


def show_loudness(controller: WindowController) -> None:
    window = controller.window
    if window.closing or window.active_dialog is not None:
        return
    if controller.playback.handoff(lambda: show_loudness(controller)):
        return
    paths, _ = QFileDialog.getOpenFileNames(
        window, "Choose audio files", "", audio_filter()
    )
    if paths and not window.closing:
        cache = controller.persistence.library_location().parent / "loudness.sqlite3"
        window.show_document_window(
            LoudnessDialog(
                tuple(Path(p) for p in paths),
                window,
                cache_path=cache,
                id3=id3_settings(controller.settings.snapshot),
            )
        )
