"""Track properties validate together before changing the disc project."""

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.writing.model import DiscTrack
from openaudiocopy.ui.workflows.copy_range import TimePositionEditor


class TrackDialog(QDialog):
    def __init__(
        self, track: DiscTrack, parent: QWidget, *, first: bool = False
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Track properties")
        self.track = track
        self.result_track = track
        self.title = QLineEdit(track.title)
        self.performer = QLineEdit(track.performer)
        self.composer = QLineEdit(track.composer)
        self.isrc = QLineEdit(track.isrc)
        self.pregap = TimePositionEditor(445500)
        self.pregap.set_position(track.pregap)
        self.postgap = TimePositionEditor(445500)
        self.postgap.set_position(track.postgap)
        self.index_one = TimePositionEditor((track.frames - 1) // 588)
        self.index_one.set_position(track.index_one // 588)
        self.indices = QTableWidget(0, 2)
        self.indices.setHorizontalHeaderLabels(("Index", "Position in track audio"))
        self.indices.horizontalHeader().setStretchLastSection(True)
        self.indices.setMinimumHeight(125)
        self.add_index = QPushButton("Add index")
        self.remove_index = QPushButton("Remove index")
        self.emphasis = QCheckBox("Pre-emphasis")
        self.emphasis.setChecked(track.pre_emphasis)
        self.copy = QCheckBox("Digital copying permitted")
        self.copy.setChecked(track.copy_permitted)
        self.error = QLabel()
        self.error.setWordWrap(True)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        form = QFormLayout()
        for label, field in (
            ("Title", self.title),
            ("Performer", self.performer),
            ("Composer", self.composer),
            ("ISRC", self.isrc),
            (
                "Additional first-track silence" if first else "Silence before track",
                self.pregap,
            ),
            ("Silence after track", self.postgap),
            ("INDEX 01 in track audio", self.index_one),
        ):
            form.addRow(label, field)
        form.addRow(self.emphasis)
        form.addRow(self.copy)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.indices)
        actions = QHBoxLayout()
        actions.addWidget(self.add_index)
        actions.addWidget(self.remove_index)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addWidget(self.error)
        layout.addWidget(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.add_index.clicked.connect(self._add_index)
        self.remove_index.clicked.connect(self._remove_index)
        for position in track.indices:
            self._add_index(position // 588)

    def _add_index(self, position: int | bool = False) -> None:
        row = self.indices.rowCount()
        if row >= 98:
            return
        self.indices.insertRow(row)
        label = QTableWidgetItem(f"{row + 2:02d}")
        label.setFlags(label.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.indices.setItem(row, 0, label)
        editor = TimePositionEditor((self.track.frames - 1) // 588)
        if type(position) is int:
            editor.set_position(position)
        else:
            previous = self.indices.cellWidget(row - 1, 1) if row else self.index_one
            assert isinstance(previous, TimePositionEditor)
            editor.set_position(previous.position + 1)
        self.indices.setCellWidget(row, 1, editor)
        self.indices.resizeRowsToContents()

    def _remove_index(self) -> None:
        row = self.indices.currentRow()
        if row < 0:
            return
        self.indices.removeRow(row)
        for row in range(self.indices.rowCount()):
            item = self.indices.item(row, 0)
            assert item is not None
            item.setText(f"{row + 2:02d}")

    def accept(self) -> None:
        try:
            indices = []
            for row in range(self.indices.rowCount()):
                editor = self.indices.cellWidget(row, 1)
                assert isinstance(editor, TimePositionEditor)
                indices.append(editor.position * 588)
            self.result_track = replace(
                self.track,
                title=self.title.text(),
                performer=self.performer.text(),
                composer=self.composer.text(),
                isrc=self.isrc.text(),
                pregap=self.pregap.position,
                postgap=self.postgap.position,
                index_one=self.index_one.position * 588,
                indices=tuple(indices),
                pre_emphasis=self.emphasis.isChecked(),
                copy_permitted=self.copy.isChecked(),
            )
        except ValueError as error:
            self.error.setText(str(error))
            return
        super().accept()


class IndexDialog(QDialog):
    def __init__(self, track: DiscTrack, index: int, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Edit INDEX {index:02d}")
        self.track = track
        self.index = index
        self.result_track = track
        self.position = TimePositionEditor((track.frames - 1) // 588)
        value = track.index_one if index == 0 else track.indices[index - 2]
        self.position.set_position(value // 588)
        self.gap = TimePositionEditor(445500)
        self.gap.set_position(track.pregap)
        self.error = QLabel()
        self.error.setWordWrap(True)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        form = QFormLayout()
        form.addRow(
            "Recorded pregap length" if index == 0 else "Position in track audio",
            self.position,
        )
        if index == 0:
            form.addRow("Additional silence", self.gap)
        else:
            self.gap.hide()
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error)
        layout.addWidget(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

    def accept(self) -> None:
        try:
            if self.index == 0:
                result = replace(
                    self.track,
                    index_one=self.position.position * 588,
                    pregap=self.gap.position,
                )
            else:
                indices = list(self.track.indices)
                indices[self.index - 2] = self.position.position * 588
                result = replace(self.track, indices=tuple(indices))
        except ValueError as error:
            self.error.setText(str(error))
            return
        self.result_track = result
        super().accept()
