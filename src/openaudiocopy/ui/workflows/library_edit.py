"""Browse and edit native library metadata without changing disc geometry."""

from dataclasses import asdict, fields, replace

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialogButtonBox,
    QFormLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QScrollArea,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.library.model import AlbumMetadata, DiscRecord, TrackRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

_NUMBERS = {"disc_number", "disc_count", "track_number_start"}
_TRACK_FIELDS = ("title", "artist", "composer", "extended")


# Field names whose generated label would hide an acronym or read oddly.
FIELD_LABELS = {
    "upc": "UPC",
    "track_number_start": "First track number",
}


class _TrackTextDelegate(QStyledItemDelegate):
    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> QWidget:
        editor = QLineEdit(parent)
        # Qt counts UTF-16 code units; native validation counts Unicode characters.
        editor.setMaxLength(2_000_000)
        return editor


class LibraryEditDialog(TaskDialog):
    def __init__(self, library: Library, record: DiscRecord, parent: QWidget) -> None:
        super().__init__(parent)

        self.setWindowTitle("Extended CD Information")
        self.resize(800, 600)
        self.library = library
        self.original = record
        self.record = record
        self.changed: set[str] = set()
        self.changed_tracks: set[tuple[int, int]] = set()

        layout = QVBoxLayout(self)
        self.status = QLabel()

        self.tabs = QTabWidget()
        self.tabs.addTab(self._create_album_tab(record), "Album")
        self.tracks = self._create_track_table(record)
        self.tabs.addTab(self.tracks, "Tracks")

        artwork = QLabel(
            "\n".join(
                f"{art.role.capitalize()}: {art.media_type}, {len(art.data):,} bytes"
                for art in record.artwork
            )
            or "No stored artwork"
        )
        artwork.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.tabs.addTab(artwork, "Artwork")

        self.tabs.addTab(self._create_checksum_table(record), "Checksum history")
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.status)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )

        for standard in (
            QDialogButtonBox.StandardButton.Save,
            QDialogButtonBox.StandardButton.Cancel,
        ):
            button = self.buttons.button(standard)
            button.setAutoDefault(False)
            button.setDefault(False)

        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def _create_album_tab(self, record: DiscRecord) -> QScrollArea:
        album = QWidget()
        form = QFormLayout(album)
        self.controls: dict[str, QLineEdit] = {}

        for attribute in fields(AlbumMetadata):
            key = attribute.name
            if key == "various_artists":
                continue

            value = getattr(record.metadata, key)
            control = QLineEdit()
            control.setMaxLength(2_000_000)
            control.setText("" if value is None else str(value))
            control.textChanged.connect(lambda _value, key=key: self.changed.add(key))
            self.controls[key] = control
            form.addRow(
                FIELD_LABELS.get(key, key.replace("_", " ").capitalize()), control
            )

        self.various = QCheckBox("Various artists")
        self.various.setTristate(True)
        if record.metadata.various_artists is None:
            self.various.setCheckState(Qt.CheckState.PartiallyChecked)
        elif record.metadata.various_artists:
            self.various.setCheckState(Qt.CheckState.Checked)
        else:
            self.various.setCheckState(Qt.CheckState.Unchecked)

        form.addRow(self.various)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(album)
        return scroll

    def _create_track_table(self, record: DiscRecord) -> QTableWidget:
        table = QTableWidget(len(record.tracks), 5)
        table.setItemDelegate(_TrackTextDelegate(table))
        table.setHorizontalHeaderLabels(
            ["Track", "Title", "Artist", "Composer", "Extended information"]
        )
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        for row, track in enumerate(record.tracks):
            number = QTableWidgetItem(str(track.number))
            number.setFlags(number.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setItem(row, 0, number)

            for column, key in enumerate(_TRACK_FIELDS, 1):
                table.setItem(row, column, QTableWidgetItem(getattr(track, key) or ""))

        table.cellChanged.connect(
            lambda row, column: self.changed_tracks.add((row, column))
        )
        return table

    def _create_checksum_table(self, record: DiscRecord) -> QTableWidget:
        checksums = QTableWidget(len(record.checksums), 7)
        checksums.setHorizontalHeaderLabels(
            ["Track", "Purpose", "Checksum", "Origin", "Run", "Coverage", "Presence"]
        )
        checksums.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        checksums.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )

        for row, checksum in enumerate(record.checksums):
            coverage = checksum.coverage
            values = (
                str(checksum.track_number),
                checksum.purpose.capitalize(),
                f"{checksum.definition.algorithm}: {checksum.value}",
                checksum.origin,
                checksum.run_id or "Unknown",
                f"{coverage.frame_count} frames at {coverage.start_frame}"
                if coverage
                else "Unknown",
                checksum.presence.capitalize(),
            )

            for column, value in enumerate(values):
                checksums.setItem(row, column, QTableWidgetItem(value))

        return checksums

    def _save(self) -> None:
        if self.busy:
            return

        try:
            updates: dict[str, str | int | bool | None] = {}

            for key in self.changed:
                text = self.controls[key].text()
                if key not in _NUMBERS:
                    updates[key] = text
                elif text:
                    updates[key] = int(text)
                else:
                    updates[key] = None

            updates["various_artists"] = (
                None
                if self.various.checkState() == Qt.CheckState.PartiallyChecked
                else self.various.isChecked()
            )
            tracks = list(self.original.tracks)

            for row, column in self.changed_tracks:
                if column > 0:
                    item = self.tracks.item(row, column)

                    assert item is not None

                    values = asdict(tracks[row])
                    values[_TRACK_FIELDS[column - 1]] = item.text()
                    tracks[row] = TrackRecord(**values)

            metadata = asdict(self.original.metadata)
            metadata.update(updates)
            self.record = replace(
                self.original,
                metadata=AlbumMetadata(**metadata),
                tracks=tuple(tracks),
            )
        except ValueError as error:
            self.status.setText(str(error))
            return

        self.tabs.setEnabled(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False)
        self.committing = True
        self.runner.start(
            lambda token: (
                token.check(),
                self.library.update(self.record, self.original.content_hash),
            )
        )

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.status.setText(result.error or "Save cancelled.")
            self.tabs.setEnabled(True)
            self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(True)
            self.committing = False
        else:
            self.accept()
