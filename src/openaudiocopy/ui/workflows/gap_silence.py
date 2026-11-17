"""EAC-style gap measurements with audition through the shared playback service."""

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.gaps import GapAnalysis, analyze_drive_gaps
from openaudiocopy.core.analysis.gaps import GapProgress, GapResult
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.playback.model import Playlist
from openaudiocopy.playback.disc import DiscSource
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.reading_settings import ReadingSettings
from openaudiocopy.ui.state import format_frames
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class GapSilenceDialog(TaskDialog):
    phase = Signal(object)
    analyzed = Signal(object)

    def __init__(
        self,
        drive: AudioDrive,
        settings: ReadingSettings,
        playback: PlaybackService,
        is_current: Callable[[], bool],
        parent: QWidget | None = None,
        *,
        first_only: bool = False,
    ) -> None:
        super().__init__(parent)
        self.drive = drive
        self.track_numbers = (drive.layout.tracks[0].number,) if first_only else None
        self.settings = settings
        self.playback = playback
        self.is_current = is_current
        self.analysis: GapAnalysis | None = None
        self._started = False
        self._dismissed = False
        self._disconnected = False
        self._closing_result: int | None = None
        self._results: dict[int, GapResult] = {}
        self._rows: dict[int, QTreeWidgetItem] = {}
        self.setWindowTitle("Test Gaps On Silence")
        self.resize(660, 340)

        self.table = QTreeWidget()
        self.table.setHeaderLabels(
            ["Gap before track", "Length", "Silence", "Peak Level", "Result"]
        )
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.header().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.header().setStretchLastSection(True)
        for track in drive.layout.tracks:
            if track.kind != TrackKind.AUDIO or (
                self.track_numbers is not None
                and track.number not in self.track_numbers
            ):
                continue
            length = (
                format_frames(track.start - track.pregap_start)
                if track.pregap_known
                else "Unknown"
            )
            row = QTreeWidgetItem([f"{track.number:02d}", length, "—", "—", "Waiting"])
            row.setData(0, Qt.ItemDataRole.UserRole, track.number)
            self._rows[track.number] = row
            self.table.addTopLevelItem(row)
        first = self.table.topLevelItem(0)
        if first is not None:
            self.table.setCurrentItem(first)

        self.message = QLabel("Testing gaps…")
        self.message.setWordWrap(True)
        self.play_button = QPushButton("Play gap")
        self.stop_button = QPushButton("Stop")
        self.close_button = QPushButton("Cancel")
        self.close_button.setDefault(True)

        self.controls = controls = QHBoxLayout()
        controls.addWidget(self.play_button)
        controls.addWidget(self.stop_button)
        controls.addStretch()
        controls.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addWidget(self.message)
        layout.addLayout(controls)

        self.phase.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        self.table.currentItemChanged.connect(self.refresh)
        self.play_button.clicked.connect(self.play)
        self.stop_button.clicked.connect(playback.stop)
        self.close_button.clicked.connect(self.reject)
        playback.changed.connect(self.refresh)
        playback.idle.connect(self._released)
        playback.error.connect(self._play_error)
        self.refresh()

    def start(self) -> None:
        if self._started or self._dismissed:
            return
        if not self.is_current():
            self.task_finished(TaskResult(error="The loaded CD changed."))
            return
        self._started = True
        self.runner.start(self.operation())
        self.refresh()

    def operation(self) -> Callable[[CancellationToken], object]:
        drive, settings, report = self.drive, self.settings, self.phase.emit
        track_numbers = self.track_numbers
        return lambda cancel: analyze_drive_gaps(
            drive,
            cancel,
            correction=settings.correction,
            overread=settings.overread,
            secure=settings.secure if settings.mode == ReadMode.SECURE else None,
            progress=report,
            track_numbers=track_numbers,
        )

    @Slot(object)
    def _progress(self, update: object) -> None:
        if not isinstance(update, GapProgress) or self._closing or not self.busy:
            return
        row = self._rows[update.track_number]
        percent = 100 * update.completed_frames / max(1, update.total_frames)
        row.setText(4, f"Testing · {percent:.0f}%")
        self.message.setText(f"Testing gap before track {update.track_number:02d}")

    def task_finished(self, result: TaskResult) -> None:
        self.close_button.setText("Close")
        if result.error or result.cancelled or not self.is_current():
            self.message.setText(
                result.error
                or (
                    "Testing cancelled."
                    if result.cancelled
                    else "Results discarded: the loaded CD changed."
                )
            )
            for row in self._rows.values():
                row.setText(4, "Not completed")
            self.refresh()
            return
        if (
            not isinstance(result.value, GapAnalysis)
            or result.value.layout != self.drive.layout
        ):
            raise TypeError("Invalid gap analysis result")

        self.analysis = result.value
        self.analyzed.emit(self.analysis)
        self._results = {gap.track_number: gap for gap in self.analysis.gaps}
        for gap in self.analysis.gaps:
            row = self._rows[gap.track_number]
            if gap.extent is not None:
                row.setText(1, format_frames(gap.extent.frames // 588))
            measured = gap.measurement
            if (
                measured is not None
                and measured.complete
                and measured.silence_percent is not None
            ):
                row.setText(2, f"{measured.silence_percent:.1f}%")
                row.setText(3, f"{100 * measured.peak / 32768:.2f}%")
            row.setText(4, gap.status.value)
            row.setToolTip(4, gap.reason)
        self.message.setText("Testing finished. Select a gap to listen.")
        self.refresh()

    def _selection(self) -> GapResult | None:
        row = self.table.currentItem()
        if row is None:
            return None
        return self._results.get(row.data(0, Qt.ItemDataRole.UserRole))

    def refresh(self, *_args: object) -> None:
        selected = self._selection()
        playable = (
            selected is not None
            and selected.extent is not None
            and selected.extent.frames > 0
        )
        self.play_button.setEnabled(
            bool(
                playable
                and not self.busy
                and not self.playback.busy
                and self._closing_result is None
                and self.is_current()
            )
        )
        self.stop_button.setEnabled(self.playback.busy and self._closing_result is None)

    def play(self) -> None:
        self.refresh()
        if not self.play_button.isEnabled():
            return
        selected = self._selection()
        assert selected is not None and selected.extent is not None
        self.playback.play(
            DiscSource(
                self.drive,
                correction=self.settings.correction,
                overread=self.settings.overread,
            ),
            Playlist(
                (selected.extent,), (f"Gap before track {selected.track_number:02d}",)
            ),
        )
        self.message.setText(f"Playing gap before track {selected.track_number:02d}")

    def _play_error(self, message: str) -> None:
        self.message.setText(f"Playback: {message}")

    def _released(self) -> None:
        if self._closing_result is not None:
            self.done(self._closing_result)

    def reject(self) -> None:
        if self.busy:
            self.close_button.setEnabled(False)
            self.message.setText("Stopping…")
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.playback.busy:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)

    def done(self, result: int) -> None:
        self._dismissed = True
        if self.playback.busy:
            self._closing_result = result
            self.setEnabled(False)
            self.playback.stop()
            return
        if not self._disconnected:
            self._disconnected = True
            self.playback.changed.disconnect(self.refresh)
            self.playback.idle.disconnect(self._released)
            self.playback.error.disconnect(self._play_error)
        self.playback.stop()
        super().done(result)
