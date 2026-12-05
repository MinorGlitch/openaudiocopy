"""EAC's Index Edit: Layout → Edit Selected Indices."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.writing.index_edit import (
    ABSOLUTE_FORMAT,
    GAP_FORMAT,
    ISRC_LENGTH,
    RELATIVE_FORMAT,
    IndexRow,
    RowKind,
    move_index,
    parse_time,
    set_flags,
    set_gap,
    set_isrc,
)
from openaudiocopy.core.writing.model import DiscProject

from .dialogs import cd_time

# EAC's placeholder for a time several rows share.
MIXED_TIME = "--:--.--"


def _flag_state(values: list[bool]) -> Qt.CheckState:
    if all(values):
        return Qt.CheckState.Checked
    if any(values):
        return Qt.CheckState.PartiallyChecked
    return Qt.CheckState.Unchecked


class IndexEditDialog(QDialog):
    """Every selected row at once, as in EAC.

    Track and Index only say which rows are edited. One row in recorded audio
    moves by its relative or absolute time; a gap of silence changes length.
    The ISRC needs every row in one track. Copy protected and Pre-emphasis are
    three-state for a mixed selection, which leaves each track as it was.
    """

    def __init__(
        self,
        project: DiscProject,
        rows: tuple[IndexRow, ...],
        selected: list[IndexRow],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.project = project
        self.rows = rows
        self.selected = selected
        self.result_project = project
        self.tracks = {row.track for row in selected}
        single = selected[0] if len(selected) == 1 else None
        one_track = len(self.tracks) == 1
        self.row = single

        self.setWindowTitle("Index Edit")

        first = project.tracks[selected[0].track]
        self.track_number = QLineEdit(f"{selected[0].number:02d}" if one_track else "-")
        self.track_number.setEnabled(False)
        self.index = QLineEdit(f"{single.index:02d}" if single else "-")
        self.index.setEnabled(False)

        self.relative_label = QLabel("Relative time :")
        self.absolute_label = QLabel("Absolute time :")
        self.relative = QLineEdit()
        self.absolute = QLineEdit()
        for field in (self.relative, self.absolute):
            field.setMaxLength(8)
            field.setEnabled(False)
        self._show_times(single)

        self.isrc = QLineEdit(first.isrc if one_track else "-")
        self.isrc.setMaxLength(ISRC_LENGTH)
        self.isrc.setEnabled(one_track)

        tracks = [project.tracks[place] for place in sorted(self.tracks)]
        self.copy_protected = self._flag(
            " Copy protected ", [not track.copy_permitted for track in tracks]
        )
        self.pre_emphasis = self._flag(
            " Pre-emphasis ", [track.pre_emphasis for track in tracks]
        )

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        form = QFormLayout()
        form.addRow("Track :", self.track_number)
        form.addRow("Index :", self.index)
        form.addRow(self.relative_label, self.relative)
        form.addRow(self.absolute_label, self.absolute)
        form.addRow("Track ISRC :", self.isrc)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.copy_protected)
        layout.addWidget(self.pre_emphasis)
        layout.addWidget(buttons)

        self.relative.textEdited.connect(self._relative_edited)
        self.absolute.textEdited.connect(self._absolute_edited)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

    @staticmethod
    def _flag(text: str, values: list[bool]) -> QCheckBox:
        box = QCheckBox(text)
        state = _flag_state(values)
        # The third state is offered only to leave a mixed selection as it is.
        box.setTristate(state == Qt.CheckState.PartiallyChecked)
        box.setCheckState(state)
        return box

    def _show_times(self, row: IndexRow | None) -> None:
        if row is None:
            self.relative.setText(MIXED_TIME)
            self.absolute.setText(MIXED_TIME)
            return
        if row.kind == RowKind.GAP:
            # EAC's gap mode: the gap's length, and no absolute time.
            self.relative_label.setText("Gap length :")
            self.absolute_label.setText("")
            self.relative.setText(cd_time(row.end - row.start))
            self.relative.setEnabled(True)
            return
        self.relative.setText(cd_time(row.relative))
        self.absolute.setText(cd_time(row.start))
        editable = row.kind == RowKind.TIMES
        self.relative.setEnabled(editable)
        self.absolute.setEnabled(editable)

    def _relative_edited(self, text: str) -> None:
        row, value = self.row, parse_time(text)
        if row is None or row.kind != RowKind.TIMES or value is None:
            return
        self.absolute.setText(cd_time(row.start + value - row.relative))

    def _absolute_edited(self, text: str) -> None:
        row, value = self.row, parse_time(text)
        if row is None or value is None:
            return
        self.relative.setText(cd_time(row.relative + value - row.start))

    def _refuse(self, message: str) -> None:
        QMessageBox.warning(self, "Error Message", message)

    def accept(self) -> None:
        project = self.project
        try:
            if self.isrc.isEnabled():
                project = set_isrc(project, next(iter(self.tracks)), self.isrc.text())
            project = self._times(project)
            project = set_flags(
                project,
                self.tracks,
                copy_protected=_choice(self.copy_protected),
                pre_emphasis=_choice(self.pre_emphasis),
            )
        except ValueError as error:
            self._refuse(str(error))
            return
        self.result_project = project
        super().accept()

    def _times(self, project: DiscProject) -> DiscProject:
        row = self.row
        if row is None or row.kind == RowKind.FIXED:
            return project
        if row.kind == RowKind.GAP:
            length = parse_time(self.relative.text())
            if length is None:
                raise ValueError(GAP_FORMAT)
            if length == row.end - row.start:
                return project
            return set_gap(project, row, length)
        if parse_time(self.relative.text()) is None:
            raise ValueError(RELATIVE_FORMAT)
        absolute = parse_time(self.absolute.text())
        if absolute is None:
            raise ValueError(ABSOLUTE_FORMAT)
        if absolute == row.start:
            return project
        return move_index(project, self.rows, row, absolute)


def _choice(box: QCheckBox) -> bool | None:
    state = box.checkState()
    if state == Qt.CheckState.PartiallyChecked:
        return None
    return state == Qt.CheckState.Checked
