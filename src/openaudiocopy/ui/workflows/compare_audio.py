"""File comparison presentation and audition through the shared playback service."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.comparison import (
    CompareProgress,
    FileComparison,
    audition_region,
    compare_files,
)
from openaudiocopy.core.comparison.model import CompareOptions, Difference, OffsetStatus
from openaudiocopy.core.models.units import SampleRange
from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


def _range_text(value: SampleRange | None) -> str:
    if value is None:
        return "—"
    return f"{value.start:,}–{value.end:,} ({value.frames:,} samples)"


def _summary(result: FileComparison) -> str:
    exact = result.exact
    if exact.identical:
        lines = [f"Identical PCM audio: {exact.compared_frames:,} samples."]
    else:
        lines = [
            "The files differ at their original positions.",
            f"{exact.mismatched_frames:,} differing samples; "
            f"{exact.first_unmatched:,} / {exact.second_unmatched:,} unmatched samples "
            "in the first / second file.",
        ]
    if result.offset.status == OffsetStatus.FOUND:
        lines.append(
            f"Sample offset: {result.offset.frames:+d} "
            "(second file position minus first file position)."
        )
    elif result.offset.status == OffsetStatus.INCONCLUSIVE:
        lines.append("Offset not determined. " + result.offset.reason)
    if result.aligned is not None:
        aligned = result.aligned
        lines.extend(
            [
                f"Aligned overlap: {aligned.compared_frames:,} samples compared, "
                f"{aligned.mismatched_frames:,} differing.",
                f"Unmatched edges: {aligned.first_unmatched:,} samples "
                "in the first file, "
                f"{aligned.second_unmatched:,} in the second. "
                "The complete files are not identical.",
            ]
        )
    shown = result.displayed
    if shown.region_count > len(shown.regions):
        lines.append(
            f"Showing {len(shown.regions):,} of {shown.region_count:,} regions. "
            "All audio was compared."
        )
    return "\n".join(lines)


class CompareAudioDialog(TaskDialog):
    progressed = Signal(object)

    def __init__(
        self,
        first: Path,
        second: Path,
        playback: PlaybackService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.paths = (first, second)
        self.playback = playback
        self.comparison: FileComparison | None = None
        self._closing_result: int | None = None
        self._dismissed = False
        self.setWindowTitle("Compare Audio Files")
        self.resize(780, 520)

        self.heading = QLabel(f"First: {first.name}\nSecond: {second.name}")
        self.heading.setToolTip(f"{first}\n{second}")
        self.heading.setWordWrap(True)
        self.detect = QCheckBox("Check for a sample offset")
        self.detect.setChecked(True)
        self.limit = QSpinBox()
        self.limit.setRange(0, 44100)
        self.limit.setValue(2351)
        self.limit.setSuffix(" samples")
        self.limit.setToolTip(
            "Search in either direction, up to this many stereo samples."
        )
        self.status = QLabel("Ready to compare.")
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.positions = QTreeWidget()
        self.positions.setHeaderLabels(("Difference", "First file", "Second file"))
        self.positions.setRootIsDecorated(False)
        self.positions.setToolTip(
            "Positions are stereo samples at 44,100 per second. "
            "End positions are exclusive."
        )
        self.play_first = QPushButton("Listen to first")
        self.play_second = QPushButton("Listen to second")
        self.stop_button = QPushButton("Stop")
        self.run_button = QPushButton("Compare again")
        self.cancel_button = QPushButton("Cancel comparison")
        self.close_button = QPushButton("Close")

        controls = QHBoxLayout()
        controls.addWidget(self.detect)
        controls.addWidget(QLabel("Search limit"))
        controls.addWidget(self.limit)
        controls.addStretch()
        buttons = QHBoxLayout()
        for button in (self.play_first, self.play_second, self.stop_button):
            buttons.addWidget(button)
        buttons.addStretch()
        for button in (self.run_button, self.cancel_button, self.close_button):
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        layout.addLayout(controls)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(self.positions, 1)
        layout.addLayout(buttons)

        self.run_button.clicked.connect(self.compare)
        self.cancel_button.clicked.connect(self.runner.cancel)
        self.close_button.clicked.connect(self.reject)
        self.play_first.clicked.connect(lambda: self.play(second=False))
        self.play_second.clicked.connect(lambda: self.play(second=True))
        self.stop_button.clicked.connect(playback.stop)
        self.positions.itemSelectionChanged.connect(self.refresh)
        self.detect.toggled.connect(self.refresh)
        self.progressed.connect(self.update_progress)
        playback.changed.connect(self.refresh)
        playback.idle.connect(self._released)
        playback.error.connect(self.playback_error)
        self.refresh()
        QTimer.singleShot(0, self.compare)

    def compare(self) -> None:
        if self.busy or self.playback.busy or self._closing or self._dismissed:
            return
        options = CompareOptions(
            detect_offset=self.detect.isChecked(), max_offset=self.limit.value()
        )
        self.comparison = None
        self.positions.clear()
        self.status.setText("Checking audio files…")
        self.runner.start(
            lambda cancel: compare_files(
                *self.paths,
                options,
                cancel,
                self.progressed.emit,
            )
        )
        self.refresh()

    def update_progress(self, event: object) -> None:
        if not isinstance(event, CompareProgress) or not self.busy:
            return
        self.status.setText(event.stage)
        self.progress.setRange(0, 1000 if event.total else 0)
        if event.total:
            self.progress.setValue(event.done * 1000 // event.total)

    def task_finished(self, result: TaskResult) -> None:
        self.progress.setRange(0, 1000)
        if isinstance(result.value, FileComparison):
            self.comparison = result.value
            self.status.setText(_summary(self.comparison))
            self.progress.setValue(1000)
            for difference in self.comparison.displayed.regions:
                QTreeWidgetItem(
                    self.positions,
                    (
                        difference.kind.value,
                        _range_text(difference.first),
                        _range_text(difference.second),
                    ),
                )
            first = self.positions.topLevelItem(0)
            if first is not None:
                self.positions.setCurrentItem(first)
            self.positions.resizeColumnToContents(0)
        else:
            self.progress.setValue(0)
            self.status.setText(
                "Comparison cancelled. No completed result."
                if result.cancelled
                else f"Comparison failed: {result.error}"
            )
        self.refresh()

    def selected(self) -> Difference | None:
        item = self.positions.currentItem()
        if self.comparison is None or item is None:
            return None
        return self.comparison.displayed.regions[
            self.positions.indexOfTopLevelItem(item)
        ]

    def play(self, *, second: bool) -> None:
        difference = self.selected()
        if (
            self.comparison is None
            or difference is None
            or self.busy
            or self._dismissed
        ):
            return
        selected = audition_region(self.comparison, difference, second=second)
        if selected is None:
            return
        source = self.comparison.second if second else self.comparison.first
        try:
            source.check_identity()
            self.playback.play(source, Playlist((selected,), (source.path.name,)))
        except (OSError, ValueError) as error:
            self.playback_error(str(error))

    def playback_error(self, text: str) -> None:
        if self.comparison is not None:
            self.status.setText(_summary(self.comparison) + "\nPlayback: " + text)

    def refresh(self) -> None:
        available = not self.busy and not self.playback.busy and not self._dismissed
        self.detect.setEnabled(available)
        self.limit.setEnabled(available and self.detect.isChecked())
        self.run_button.setEnabled(available)
        self.cancel_button.setEnabled(self.busy)
        self.stop_button.setEnabled(self.playback.busy)
        selected = self.selected()
        self.play_first.setEnabled(
            available and selected is not None and selected.first is not None
        )
        self.play_second.setEnabled(
            available and selected is not None and selected.second is not None
        )

    def _released(self) -> None:
        if self._closing_result is not None:
            self.done(self._closing_result)

    def done(self, result: int) -> None:
        if self.busy:
            self.reject()
            return
        if self.playback.busy:
            self._closing_result = result
            self.setEnabled(False)
            self.playback.stop()
            return
        if not self._dismissed:
            self._dismissed = True
            self.playback.changed.disconnect(self.refresh)
            self.playback.idle.disconnect(self._released)
            self.playback.error.disconnect(self.playback_error)
        super().done(result)


def show_comparison(controller: WindowController) -> None:
    window = controller.window
    if window.closing or controller.engine.busy or window.active_dialog is not None:
        return
    if controller.playback.handoff(lambda: show_comparison(controller)):
        return
    first, _ = QFileDialog.getOpenFileName(
        window, "Select first audio file", "", "Audio files (*.wav *.wave *.flac *.mp3)"
    )
    if not first or window.closing:
        return
    second, _ = QFileDialog.getOpenFileName(
        window,
        "Select second audio file",
        str(Path(first).parent),
        "Audio files (*.wav *.wave *.flac *.mp3)",
    )
    if not second or window.closing:
        return
    window.show_dialog(
        CompareAudioDialog(
            Path(first),
            Path(second),
            controller.playback.service,
            window,
        )
    )
