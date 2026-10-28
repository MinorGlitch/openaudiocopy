"""Browse and edit native library metadata without changing disc geometry."""

from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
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


@dataclass(frozen=True, slots=True)
class _Page:
    library: Library
    count: int
    rows: tuple[tuple[str, str | None, str | None], ...]


class LibraryEditDialog(TaskDialog):
    def __init__(self, library: Library, record: DiscRecord, parent: QWidget) -> None:
        super().__init__(parent)

        self.setWindowTitle("Library Disc Information")
        self.resize(800, 600)
        self.library = library
        self.original = record
        self.record = record
        self.changed: set[str] = set()
        self.changed_tracks: set[tuple[int, int]] = set()

        layout = QVBoxLayout(self)
        self.status = QLabel(
            "Edit album and track information. Disc positions remain unchanged."
        )
        layout.addWidget(self.status)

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
        layout.addWidget(self.tabs)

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
            form.addRow(key.replace("_", " ").capitalize(), control)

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


class LibraryDialog(TaskDialog):
    def __init__(
        self, library_path: Path, parent: QWidget, *, can_apply: bool = False
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Browse Database")
        self.resize(800, 570)

        self.library_path = library_path
        self.library: Library | None = None
        self.offset = 0

        self.selected_record: DiscRecord | None = None
        self._action = "list"
        self._editor: LibraryEditDialog | None = None
        self._can_apply = can_apply

        layout = QVBoxLayout(self)
        self.status = QLabel("Reading library…")
        layout.addWidget(self.status)

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels(["Artist", "Album"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        layout.addWidget(self.table)

        controls = QHBoxLayout()
        self.previous = QPushButton("Previous")
        self.next = QPushButton("Next")
        self.edit = QPushButton("Edit…")
        self.apply = QPushButton("Apply to current disc")
        close = QPushButton("Close")

        for button in (self.previous, self.next, self.edit, self.apply, close):
            controls.addWidget(button)

        layout.addLayout(controls)
        self.previous.clicked.connect(lambda: self._page(-200))
        self.next.clicked.connect(lambda: self._page(200))
        self.edit.clicked.connect(lambda: self._select("edit"))
        self.apply.clicked.connect(lambda: self._select("apply"))
        close.clicked.connect(self.reject)
        self.table.itemDoubleClicked.connect(lambda _item: self._select("edit"))
        self._load()

    @property
    def busy(self) -> bool:
        return super().busy or (self._editor is not None and self._editor.busy)

    def reject(self) -> None:
        if self._editor is not None:
            self._closing = True
            self._editor.reject()
        else:
            super().reject()

    def _page(self, step: int) -> None:
        if self.busy:
            return

        self.offset = max(0, self.offset + step)
        self._load()

    def _load(self) -> None:
        if self.runner.busy:
            return

        self._action = "list"

        for button in (self.previous, self.next, self.edit, self.apply):
            button.setEnabled(False)

        offset = self.offset
        library = self.library

        def load(_token: object) -> _Page:
            store = library or Library(self.library_path)
            return _Page(store, store.count(), store.list_discs(offset=offset))

        self.runner.start(load)

    def _select(self, action: str) -> None:
        row = self.table.currentRow()
        item = self.table.item(row, 0)
        if item is None or self.busy:
            return

        identifier = item.data(Qt.ItemDataRole.UserRole)
        library = self.library

        assert library is not None

        self._action = action

        for button in (self.previous, self.next, self.edit, self.apply):
            button.setEnabled(False)

        self.runner.start(lambda _token: library.get(identifier))

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.status.setText(result.error or "Cancelled.")
            return

        if self._action == "list":
            assert isinstance(result.value, _Page)

            self.library = result.value.library
            count, rows = result.value.count, result.value.rows
            self.table.setRowCount(len(rows))

            for index, (identifier, artist, title) in enumerate(rows):
                item = QTableWidgetItem(artist or "")
                item.setData(Qt.ItemDataRole.UserRole, identifier)
                self.table.setItem(index, 0, item)
                self.table.setItem(index, 1, QTableWidgetItem(title or ""))

            self.status.setText(f"{count} discs in the library")
            self.previous.setEnabled(self.offset > 0)
            self.next.setEnabled(self.offset + 200 < count)
            self.edit.setEnabled(bool(rows))
            self.apply.setEnabled(bool(rows) and self._can_apply)

            if rows:
                self.table.selectRow(0)
        else:
            assert isinstance(result.value, DiscRecord)

            if self._action == "apply":
                self.selected_record = result.value
                self.accept()
            else:
                assert self.library is not None

                self._editor = LibraryEditDialog(self.library, result.value, self)
                self._editor.setWindowModality(Qt.WindowModality.WindowModal)
                self._editor.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                self._editor.finished.connect(self._edited)
                self._editor.show()

    def _edited(self, _result: int) -> None:
        self._editor = None

        if self._closing:
            super().reject()
        else:
            self._load()
