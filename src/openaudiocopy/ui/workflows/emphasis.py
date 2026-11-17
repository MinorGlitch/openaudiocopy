"""Review physical emphasis indications and explicit choices per inserted track."""

from dataclasses import replace

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.emphasis import detect_drive_emphasis
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.layout.emphasis import EmphasisDetection
from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisOverride
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class EmphasisDialog(TaskDialog):
    progress = Signal(int)

    def __init__(self, drive: AudioDrive, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.drive = drive
        self.disc_layout = drive.layout
        self.applied: DiscLayout | None = None
        self._dismissed = False
        self.setWindowTitle("Pre-emphasis")
        self.resize(670, 370)

        self.table = QTreeWidget()
        self.table.setHeaderLabels(["Track", "TOC", "Subchannel", "Playback / export"])
        self.table.setRootIsDecorated(False)
        self.table.header().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.rows: dict[int, QTreeWidgetItem] = {}
        self.choices: dict[int, QComboBox] = {}
        for track in drive.layout.tracks:
            if track.kind != TrackKind.AUDIO:
                continue
            row = QTreeWidgetItem([f"{track.number:02d}", "", "", ""])
            self.table.addTopLevelItem(row)
            choice = QComboBox()
            for value, label in (
                (EmphasisOverride.AUTO, "Use detected indication"),
                (EmphasisOverride.PRESENT, "Pre-emphasis present"),
                (EmphasisOverride.ABSENT, "No pre-emphasis"),
            ):
                choice.addItem(label, value)
            choice.setCurrentIndex(choice.findData(track.emphasis.override))
            self.table.setItemWidget(row, 3, choice)
            self.rows[track.number] = row
            self.choices[track.number] = choice

        self.message = QLabel()
        self.message.setWordWrap(True)
        self.scan = QPushButton("Detect again")
        self.apply = QPushButton("Apply")
        self.close_button = QPushButton("Cancel")
        buttons = QHBoxLayout()
        buttons.addWidget(self.scan)
        buttons.addStretch()
        buttons.addWidget(self.apply)
        buttons.addWidget(self.close_button)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addWidget(self.message)
        layout.addLayout(buttons)

        self.scan.clicked.connect(self.start)
        self.apply.clicked.connect(self._apply)
        self.close_button.clicked.connect(self.reject)
        self.progress.connect(
            lambda number: self.message.setText(f"Checking track {number:02d}…"),
            Qt.ConnectionType.QueuedConnection,
        )
        self._refresh()

    def _refresh(self) -> None:
        for track in self.disc_layout.tracks:
            if track.number not in self.rows:
                continue
            value = track.emphasis
            row = self.rows[track.number]
            row.setText(
                1, "Unknown" if value.toc is None else "Yes" if value.toc else "No"
            )
            row.setText(
                2,
                value.subchannel.value.capitalize() if value.checked else "Not checked",
            )
            row.setToolTip(
                2,
                "TOC and subchannel disagree"
                if value.status == Emphasis.CONFLICT
                else "",
            )
        self.scan.setEnabled(not self.busy)
        self.apply.setEnabled(not self.busy)

    def start(self) -> None:
        if self.busy or self._closing or self._dismissed:
            return
        drive, progress = self.drive, self.progress.emit
        self.runner.start(lambda cancel: detect_drive_emphasis(drive, cancel, progress))
        self._refresh()

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.message.setText(result.error or "Detection cancelled.")
        elif isinstance(result.value, EmphasisDetection):
            self.disc_layout = result.value.layout
            conflicts = [
                t.number
                for t in self.disc_layout.tracks
                if t.emphasis.status == Emphasis.CONFLICT
            ]
            self.message.setText(
                "Choose an indication for conflicting tracks." if conflicts else ""
            )
            self.message.setToolTip("\n".join(result.value.issues))
        else:
            raise TypeError("Invalid pre-emphasis detection result")
        self._refresh()

    def _apply(self) -> None:
        if self.busy:
            return
        tracks = tuple(
            replace(
                track,
                emphasis=replace(
                    track.emphasis,
                    override=EmphasisOverride(self.choices[track.number].currentData()),
                ),
            )
            if track.number in self.choices
            else track
            for track in self.disc_layout.tracks
        )
        self.applied = replace(self.disc_layout, tracks=tracks)
        self.accept()

    def done(self, result: int) -> None:
        self._dismissed = True
        super().done(result)
