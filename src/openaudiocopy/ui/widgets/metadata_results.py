"""Provider-neutral edition selection and a complete, read-only track preview."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.metadata.models import MetadataCandidate


def label_text(candidate: MetadataCandidate) -> str:
    labels = tuple(
        " / ".join(part for part in (label.name, label.catalogue_number) if part)
        for label in candidate.details.labels
    )
    return "; ".join(filter(None, labels)) or candidate.record.metadata.publisher or ""


def disc_text(candidate: MetadataCandidate) -> str:
    album = candidate.record.metadata
    if album.disc_number is None:
        return ""
    if album.disc_count is None:
        return str(album.disc_number)
    return f"{album.disc_number} of {album.disc_count}"


class MetadataResults(QTableWidget):
    candidate_selected = Signal(int)

    def __init__(self) -> None:
        super().__init__(0, 8)
        self.setHorizontalHeaderLabels(
            [
                "Album",
                "Artist",
                "Date",
                "Country",
                "Label / catalogue",
                "Format",
                "Disc",
                "Edition",
            ]
        )
        self.setAccessibleName("Matching releases")
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.verticalHeader().hide()
        self.setWordWrap(False)
        self.setMinimumHeight(95)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for column, width in enumerate((140, 140, 95, 65, 155, 65, 60, 180)):
            self.setColumnWidth(column, width)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        self.itemSelectionChanged.connect(self._selection_changed)

    def candidate_index(self) -> int:
        rows = self.selectionModel().selectedRows()
        if not rows:
            return -1
        item = self.item(rows[0].row(), 0)
        assert item is not None
        return int(item.data(Qt.ItemDataRole.UserRole))

    def _selection_changed(self) -> None:
        self.candidate_selected.emit(self.candidate_index())

    def populate(self, candidates: tuple[MetadataCandidate, ...]) -> None:
        self.blockSignals(True)
        self.setSortingEnabled(False)
        self.clearContents()
        self.setRowCount(len(candidates))
        for index, candidate in enumerate(candidates):
            self._write_row(index, index, candidate)
        self.setSortingEnabled(True)
        self.setCurrentCell(-1, -1)
        self.clearSelection()
        if len(candidates) == 1:
            self.selectRow(0)
        self.blockSignals(False)
        self._selection_changed()

    def _write_row(self, row: int, index: int, candidate: MetadataCandidate) -> None:
        album = candidate.record.metadata
        values = (
            album.title or "Untitled album",
            album.artist or "",
            candidate.details.date or album.year or "",
            candidate.details.country,
            label_text(candidate),
            candidate.details.format,
            disc_text(candidate),
            candidate.description,
        )
        for column, value in enumerate(values):
            item = self.item(row, column)
            if item is None:
                item = QTableWidgetItem()
                self.setItem(row, column, item)
            item.setText(value)
            item.setToolTip(value)
            # Sorting moves rows; keep the candidate identity with each item.
            item.setData(Qt.ItemDataRole.UserRole, index)

    def update_candidate(self, index: int, candidate: MetadataCandidate) -> None:
        for row in range(self.rowCount()):
            item = self.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) == index:
                blocked = self.blockSignals(True)
                sorting = self.isSortingEnabled()
                self.setSortingEnabled(False)
                self._write_row(row, index, candidate)
                self.setSortingEnabled(sorting)
                self.blockSignals(blocked)
                return


class MetadataPreview(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.details = QLabel("Select a release to see its tracks.")
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.tracks = QTableWidget(0, 4)
        self.tracks.setAccessibleName("Release tracks")
        self.tracks.setHorizontalHeaderLabels(["Track", "Title", "Artist", "Length"])
        self.tracks.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tracks.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tracks.verticalHeader().hide()
        self.tracks.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.tracks.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.details)
        layout.addWidget(self.tracks)

    def populate(self, candidate: MetadataCandidate | None) -> None:
        self.tracks.setRowCount(0)
        if candidate is None:
            self.details.setText("Select a release to see its tracks.")
            return
        album = candidate.record.metadata
        details = [candidate.source, album.title or "Untitled album"]
        details.extend(
            value
            for value in (
                album.artist,
                candidate.details.date or album.year,
                candidate.details.country,
                label_text(candidate),
                candidate.details.format,
                f"Disc {disc_text(candidate)}" if disc_text(candidate) else "",
                f"Barcode: {album.upc}" if album.upc else "",
                candidate.description,
            )
            if value
        )
        self.details.setText(" · ".join(details))
        self.tracks.setRowCount(len(candidate.record.tracks))
        for row, track in enumerate(candidate.record.tracks):
            length = ""
            if track.duration is not None:
                seconds = track.duration // 75
                length = f"{seconds // 60}:{seconds % 60:02d}"
            values = (str(track.number), track.title or "", track.artist or "", length)
            for column, value in enumerate(values):
                self.tracks.setItem(row, column, QTableWidgetItem(value))
