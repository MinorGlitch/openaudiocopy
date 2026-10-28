"""Extraction progress preview.

The demonstration clock does not perform reading, encoding or verification.
"""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.ui.availability import PREVIEW_ONLY, mark_unimplemented

from .error_correction import ErrorCorrectionIndicator
from .state import ExtractionPhase, TrackOutcome, TrackResult


class ProgressGroup(QGroupBox):
    """The repeated progress, speed, time and remaining-time arrangement."""

    def __init__(
        self,
        title: str,
        label: str,
        parent: QWidget | None = None,
        *,
        show_position: bool = False,
    ) -> None:
        super().__init__(title, parent)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(False)

        self.percent = QLabel("0.0 %")
        self.speed = QLabel("—")

        self.elapsed = QLabel("—")
        self.remaining = QLabel("—")

        grid = QGridLayout(self)
        grid.setHorizontalSpacing(12)

        progress_row = QHBoxLayout()
        progress_row.addWidget(self.bar, 1)

        self.position = QLabel("—")
        self.position.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.position.setMinimumWidth(65)
        self.position.setVisible(show_position)
        progress_row.addWidget(self.position)
        grid.addLayout(progress_row, 0, 0, 1, 4)

        for row, values in enumerate(
            (
                (label, self.percent, "Time", self.elapsed),
                ("Speed", self.speed, "Est. Remaining", self.remaining),
            ),
            start=1,
        ):
            for column, value in enumerate(values):
                grid.addWidget(
                    QLabel(value) if isinstance(value, str) else value, row, column
                )

        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)

    def set_percent(self, percent: float) -> None:
        self.bar.setValue(round(percent))
        self.percent.setText(f"{percent:.1f} %")


class ExtractionDialog(QDialog):
    """Nonblocking extraction preview with explicit queued/running/terminal states.

    Call start() to begin the demonstration. advance() is also available for
    deterministic UI tests and screenshot capture, without waiting on a clock.
    With demo=False no clock runs; real extraction is deliberately unavailable.
    """

    phase_changed = Signal(str)

    def __init__(
        self,
        track_titles: list[str],
        parent: QWidget | None = None,
        demo: bool = True,
        *,
        track_numbers: list[int] | None = None,
        mode: str = "Copy",
        output_format: str = "wav",
    ) -> None:
        if track_numbers is not None and len(track_numbers) != len(track_titles):
            raise ValueError("track_numbers must match track_titles in length")

        if track_numbers is not None and any(number < 1 for number in track_numbers):
            raise ValueError("track numbers must be positive")

        if not mode.strip() or not output_format.strip(". "):
            raise ValueError("mode and output_format must not be empty")

        super().__init__(parent)

        self.mode = mode
        self.output_format = output_format.lstrip(".")
        self.track_numbers = tuple(
            track_numbers
            if track_numbers is not None
            else range(1, len(track_titles) + 1)
        )

        self.setWindowTitle("Extracting Audio Data" + (" — UI preview" if demo else ""))
        self.setModal(True)
        self.resize(440, 530)

        self.demo = demo
        self.phase = ExtractionPhase.QUEUED
        self.track_titles = tuple(track_titles)
        self._track = 0
        self._percent = 0
        self._results: list[TrackResult] = []

        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.advance)

        layout = QVBoxLayout(self)
        self.preview_notice = QLabel(
            "UI preview: no audio is read or written."
            if demo
            else "Audio extraction is not connected yet."
        )
        self.preview_notice.setWordWrap(True)
        layout.addWidget(self.preview_notice)

        self.copy_track = QLabel(f"{self.mode} Track")
        self.filename = QLabel("Filename : —")
        self.filename.setWordWrap(True)
        layout.addWidget(self.copy_track)
        layout.addWidget(self.filename)

        self.track_progress = ProgressGroup(
            "Track Progress", "Track", parent=self, show_position=True
        )
        self.total_progress = ProgressGroup("Total Progress", "Total", parent=self)
        layout.addWidget(self.track_progress)
        layout.addWidget(self.total_progress)

        status_row = QHBoxLayout()
        status_row.addWidget(QLabel("Status"))
        status_row.addStretch()
        status_row.addWidget(QLabel("Error correction :"))
        self.error_correction = ErrorCorrectionIndicator()
        status_row.addWidget(self.error_correction)
        layout.addLayout(status_row)

        self.status = QListWidget()
        self.status.setMinimumHeight(110)
        self.status.addItem(
            "Queued for UI preview" if demo else "Waiting for an audio backend"
        )
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.start_button = QPushButton("Start preview")
        mark_unimplemented(self.start_button, PREVIEW_ONLY)
        mark_unimplemented(self.preview_notice, PREVIEW_ONLY)
        self.start_button.setEnabled(demo and bool(track_titles))
        self.start_button.clicked.connect(self.start)

        self.skip_button = QPushButton("Skip Track")
        self.skip_button.setEnabled(False)
        self.skip_button.clicked.connect(self.skip_track)

        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.skip_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)

    @property
    def results(self) -> tuple[TrackResult, ...]:
        return tuple(self._results)

    def _set_phase(self, phase: ExtractionPhase) -> None:
        self.phase = phase
        self.phase_changed.emit(phase.value)

    def start(self) -> None:
        if (
            self.phase != ExtractionPhase.QUEUED
            or not self.demo
            or not self.track_titles
        ):
            return

        self._set_phase(ExtractionPhase.RUNNING)
        self.start_button.setEnabled(False)
        self.start_button.hide()
        self.skip_button.setEnabled(True)
        self._show_track()
        self.timer.start()

    def _show_track(self) -> None:
        number = self.track_numbers[self._track]
        self.copy_track.setText(f"{self.mode} Track {number}")
        self.filename.setText(
            f"Filename : {number:02d} "
            f"{self.track_titles[self._track]}.{self.output_format}"
        )
        self.status.addItem(
            f"UI preview: {self.mode.lower()} track {number}: "
            f"{self.track_titles[self._track]}"
        )
        self.status.scrollToBottom()
        self.track_progress.set_percent(0)

    def advance(self) -> None:
        if self.phase != ExtractionPhase.RUNNING:
            return

        self._percent = min(100, self._percent + 5)
        self.track_progress.set_percent(self._percent)
        total = (100 * self._track + self._percent) // len(self.track_titles)
        self.total_progress.set_percent(total)

        if self._percent == 100:
            self._finish_track(TrackOutcome.PREVIEW_COMPLETE)

    def skip_track(self) -> None:
        if self.phase == ExtractionPhase.RUNNING:
            self._finish_track(TrackOutcome.SKIPPED)

    def _finish_track(self, outcome: TrackOutcome) -> None:
        number = self.track_numbers[self._track]
        self._results.append(
            TrackResult(number, self.track_titles[self._track], outcome)
        )
        self.status.addItem(f"Track {number}: {outcome}")
        self._track += 1
        self._percent = 0
        self.total_progress.set_percent(100 * self._track // len(self.track_titles))

        if self._track == len(self.track_titles):
            self.timer.stop()
            self.skip_button.setEnabled(False)
            self.cancel_button.setText("OK")
            self.status.addItem(
                "UI preview finished. No audio files or verification results created."
            )
            self.status.scrollToBottom()
            self._set_phase(ExtractionPhase.COMPLETED)
        else:
            self._show_track()

    def reject(self) -> None:
        if self.phase == ExtractionPhase.COMPLETED:
            self.accept()
            return

        if self.phase in (ExtractionPhase.RUNNING, ExtractionPhase.QUEUED):
            self.timer.stop()

            for index in range(self._track, len(self.track_titles)):
                outcome = (
                    TrackOutcome.CANCELLED
                    if index == self._track
                    else TrackOutcome.WAITING
                )
                self._results.append(
                    TrackResult(
                        self.track_numbers[index], self.track_titles[index], outcome
                    )
                )

            self._set_phase(ExtractionPhase.CANCELLED)

        super().reject()

    def done(self, result: int) -> None:
        self.timer.stop()
        super().done(result)
