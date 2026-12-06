"""Search, review and maintain saved discs without requiring an inserted CD."""

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.library_files import (
    backup_library,
    export_records,
    restore_library,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.library.model import DiscRecord, TrackRecord
from openaudiocopy.library.query import (
    LibraryFilter,
    LibraryPage,
    LibraryQuery,
    LibraryRow,
    delete_records,
    search_library,
)
from openaudiocopy.library.repository import Library
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

from .library_edit import LibraryEditDialog


def _track_duration(track: TrackRecord) -> str:
    if track.duration is None:
        return ""
    seconds = (int(track.duration) + 37) // 75
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _clipboard_text(record: DiscRecord) -> str:
    album = record.metadata
    heading = " / ".join(value for value in (album.artist, album.title) if value)
    lines = [heading, ""]
    for track in record.tracks:
        title = track.title or ""
        if track.artist and track.artist != album.artist:
            title = f"{track.artist} / {title}"
        lines.append(f"{track.number:02d}.\t{title}\t\t{_track_duration(track)}")
    return "\r\n".join(lines) + "\r\n"


class LibraryDialog(TaskDialog):
    lookup_requested = Signal(object)
    queue_requested = Signal()
    # A record saved from Extended CD Information.
    record_saved = Signal(object)

    def __init__(
        self, library_path: Path, parent: QWidget, *, can_apply: bool = False
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Browsing Database")
        self.resize(840, 520)
        self.library_path = library_path
        self.library: Library | None = None
        self.offset = 0
        self.selected_record: DiscRecord | None = None
        self._rows: tuple[LibraryRow, ...] = ()
        self._action = ""
        self._editor: LibraryEditDialog | None = None
        self._can_apply = can_apply
        self._reload_pending = False
        self._last_message = ""
        self._closed = False
        self._roots: dict[str, QTreeWidgetItem] = {}
        self._expanded_id: str | None = None
        self._selected_track: int | None = None

        self.search = QLineEdit()
        self.search.setMaxLength(1000)
        self.search.setPlaceholderText("Search artists, albums, tracks or identifiers")
        self.search.setAccessibleName("Search library")
        self.filter = QComboBox()
        for value in LibraryFilter:
            self.filter.addItem(value.value, value)
        self.sort = QComboBox()
        for label, key in (("Artist", "artist"), ("Album", "title"), ("Year", "year")):
            self.sort.addItem(label, key)
        self.table = QTreeWidget()
        self.table.setHeaderLabels(
            ["Disc / track", "Artist", "Year", "Length / tracks", "Artwork"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.header()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.previous = QPushButton("Previous")
        self.next = QPushButton("Next")
        self.edit = QPushButton("Extended…")
        self.clipboard = QPushButton("Clipboard")
        self.apply = QPushButton("Apply CD")
        self.lookup = QPushButton("Look up selected…")
        self.queue = QPushButton("Metadata queries…")
        self.delete = QPushButton("Delete CD…")
        self.export = QPushButton("Export selected…")
        self.backup = QPushButton("Back up…")
        self.restore = QPushButton("Restore…")
        close = QPushButton("OK")
        self.more = QToolButton()
        self.more.setText("Library tools")
        self.more.setCheckable(True)
        self.more.setArrowType(Qt.ArrowType.RightArrow)
        self.more.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._buttons = (
            self.previous,
            self.next,
            self.edit,
            self.clipboard,
            self.apply,
            self.lookup,
            self.queue,
            self.delete,
            self.export,
            self.backup,
            self.restore,
        )

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("List of all CDs in database"))
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.filter)
        search_row.addWidget(self.sort)
        search_row.addWidget(self.more)
        layout.addLayout(search_row)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        self.tools = QWidget()
        tools = QHBoxLayout(self.tools)
        tools.setContentsMargins(0, 0, 0, 0)
        for button in (self.lookup, self.queue, self.export, self.backup, self.restore):
            tools.addWidget(button)
        tools.addStretch()
        self.tools.hide()
        layout.addWidget(self.tools)
        bottom = QHBoxLayout()
        for button in (self.previous, self.next):
            bottom.addWidget(button)
        bottom.addStretch()
        for button in (self.edit, self.clipboard, self.apply, self.delete):
            bottom.addWidget(button)
        bottom.addWidget(close)
        layout.addLayout(bottom)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(200)
        self._debounce.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self._debounce.start())
        self.filter.currentIndexChanged.connect(self.refresh)
        self.sort.currentIndexChanged.connect(self.refresh)
        self.previous.clicked.connect(lambda: self._page(-200))
        self.next.clicked.connect(lambda: self._page(200))
        self.edit.clicked.connect(lambda: self._select("edit"))
        self.clipboard.clicked.connect(lambda: self._select("clipboard"))
        self.apply.clicked.connect(lambda: self._select("apply"))
        self.lookup.clicked.connect(
            lambda: self.lookup_requested.emit(self.selection())
        )
        self.queue.clicked.connect(self.queue_requested.emit)
        self.delete.clicked.connect(self._delete)
        self.export.clicked.connect(self._export)
        self.backup.clicked.connect(self._backup)
        self.restore.clicked.connect(self._restore)
        close.clicked.connect(self.reject)
        self.more.toggled.connect(self._show_tools)
        self.table.itemExpanded.connect(self._expand)
        self.table.itemDoubleClicked.connect(
            lambda item, _column: self._select("edit") if item.parent() else None
        )
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self._count = 0
        self._load()

    def _show_tools(self, visible: bool) -> None:
        self.tools.setVisible(visible)
        self.more.setArrowType(
            Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow
        )

    def _expand(self, item: QTreeWidgetItem) -> None:
        identifier = item.data(0, Qt.ItemDataRole.UserRole)
        if self.library is None or self.busy or item.childCount() != 1:
            return
        child = item.child(0)
        if child is None or child.data(0, Qt.ItemDataRole.UserRole) is not None:
            return
        self._expanded_id = identifier
        library = self.library
        self._run("expand", lambda _cancel: library.get(identifier))

    @property
    def busy(self) -> bool:
        return super().busy or (self._editor is not None and self._editor.busy)

    def reject(self) -> None:
        self._debounce.stop()
        if self._editor is not None:
            self._closing = True
            self._editor.reject()
        else:
            super().reject()

    def done(self, result: int) -> None:
        self._closed = True
        super().done(result)

    def selection(self) -> tuple[LibraryRow, ...]:
        selected = {
            item.data(0, Qt.ItemDataRole.UserRole)
            for item in self.table.selectedItems()
        }
        return tuple(row for row in self._rows if row.identifier in selected)

    def _selection_changed(self) -> None:
        idle = not self.busy and not self._closed and self.library is not None
        selected = len(self.selection())
        self.table.setEnabled(idle)
        for button in self._buttons:
            button.setEnabled(idle)
        self.previous.setEnabled(idle and self.offset > 0)
        self.next.setEnabled(idle and self.offset + 200 < self._count)
        self.edit.setEnabled(idle and selected == 1)
        self.clipboard.setEnabled(idle and selected == 1)
        self.apply.setEnabled(idle and selected == 1 and self._can_apply)
        for button in (self.lookup, self.delete, self.export):
            button.setEnabled(idle and selected > 0)

    def refresh(self, *_args: object) -> None:
        self.offset = 0
        self._load()

    def _page(self, step: int) -> None:
        if not self.busy:
            self.offset = max(0, self.offset + step)
            self._load()

    def _run(
        self,
        action: str,
        operation: Callable[[CancellationToken], object],
        *,
        committing: bool = False,
    ) -> None:
        if self.busy or self._closed:
            return
        self._action = action
        self.committing = committing
        self.runner.start(operation)
        self._selection_changed()

    def _load(self) -> None:
        if self._closed or self._closing:
            return
        if self.busy:
            self._reload_pending = True
            if self._action == "list":
                self.runner.cancel()
            return
        self._reload_pending = False
        query = LibraryQuery(
            text=self.search.text(),
            filter=LibraryFilter(self.filter.currentData()),
            sort=self.sort.currentData(),
        )
        offset, path, existing = self.offset, self.library_path, self.library
        self.status.setText("Reading library…")

        def load(cancel: CancellationToken) -> tuple[Library, LibraryPage]:
            library = existing or Library(path)
            return library, search_library(library, query, cancel, offset=offset)

        self._run("list", load)

    def _select(self, action: str) -> None:
        selected, library = self.selection(), self.library
        if len(selected) == 1 and library is not None:
            items = self.table.selectedItems()
            self._selected_track = (
                items[0].data(0, Qt.ItemDataRole.UserRole + 1)
                if len(items) == 1
                else None
            )

            def load(_cancel: CancellationToken) -> DiscRecord | str:
                record = library.get(selected[0].identifier)
                return _clipboard_text(record) if action == "clipboard" else record

            self._run(action, load)

    def _delete(self) -> None:
        selected, library = self.selection(), self.library
        if not selected or library is None or self.busy:
            return
        answer = QMessageBox.question(
            self,
            "Delete saved discs",
            f"Delete {len(selected)} saved disc(s), including their checksum history "
            "and pending queries? Audio files will remain unchanged.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._last_message = f"Deleted {len(selected)} disc(s)."
            self._run(
                "write",
                lambda cancel: delete_records(library, selected, cancel),
                committing=True,
            )

    def _export(self) -> None:
        selected, library = self.selection(), self.library
        if not selected or library is None or self.busy:
            return
        name, chosen = QFileDialog.getSaveFileName(
            self,
            "Export selected discs",
            "Disc information.csv",
            "CSV (*.csv);;Text (*.txt)",
        )
        if name:
            ids = tuple(row.identifier for row in selected)
            self._last_message = "Disc information exported."
            self._run(
                "write",
                lambda cancel: export_records(
                    library,
                    ids,
                    Path(name),
                    cancel,
                    csv_format=chosen.startswith("CSV"),
                ),
                committing=True,
            )

    def _backup(self) -> None:
        library = self.library
        if library is None or self.busy:
            return
        name, _ = QFileDialog.getSaveFileName(
            self, "Back up library", "OpenAudioCopy.sqlite3", "Library (*.sqlite3)"
        )
        if name:
            self._last_message = "Library backup saved."
            self._run(
                "write",
                lambda cancel: backup_library(library, Path(name), cancel),
                committing=True,
            )

    def _restore(self) -> None:
        library = self.library
        if library is None or self.busy:
            return
        name, _ = QFileDialog.getOpenFileName(
            self, "Restore library", "", "Library (*.sqlite *.sqlite3)"
        )
        if not name:
            return
        answer = QMessageBox.question(
            self,
            "Restore library",
            "Replace the saved discs with this backup? "
            "Current pending metadata queries will be cleared.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._last_message = "Library restored."
            self._run(
                "write",
                lambda cancel: restore_library(library, Path(name), cancel),
                committing=True,
            )

    def task_finished(self, result: TaskResult) -> None:
        self.committing = False
        if self._action == "list" and self._reload_pending:
            self._load()
            return
        if result.error or result.cancelled:
            self._last_message = ""
            self.status.setText(result.error or "Cancelled.")
            if self._action == "expand":
                item = self._roots.get(self._expanded_id or "")
                if item is not None:
                    item.setExpanded(False)
                self._expanded_id = None
        elif self._action == "list":
            assert isinstance(result.value, tuple)
            library, page = result.value
            assert isinstance(library, Library) and isinstance(page, LibraryPage)
            self.library, self._rows = library, page.rows
            self.offset, self._count = page.offset, page.count
            self.table.clear()
            self._roots.clear()
            for record in page.rows:
                item = QTreeWidgetItem(
                    self.table,
                    (
                        record.title,
                        record.artist,
                        record.year,
                        str(record.tracks),
                        "Yes" if record.artwork else "No",
                    ),
                )
                item.setData(0, Qt.ItemDataRole.UserRole, record.identifier)
                self._roots[record.identifier] = item
                placeholder = QTreeWidgetItem(item, ("Loading tracks…",))
                placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            message = f"{page.count} disc(s)"
            if self.filter.currentData() == LibraryFilter.DUPLICATES:
                message += (
                    " · Matching layouts may be different releases. "
                    "Review before deleting."
                )
            self.status.setText(self._last_message or message)
            self._last_message = ""
            if page.rows:
                first = self.table.topLevelItem(0)
                assert first is not None
                self.table.setCurrentItem(first)
        elif self._action == "clipboard":
            assert isinstance(result.value, str)
            QApplication.clipboard().setText(result.value)
            self.status.setText("CD information copied.")
        elif self._action == "expand":
            assert isinstance(result.value, DiscRecord)
            item = self._roots.get(self._expanded_id or "")
            if item is not None:
                item.takeChildren()
                for row, track in enumerate(result.value.tracks):
                    child = QTreeWidgetItem(
                        item,
                        (
                            f"{track.number:02d}. {track.title or ''}",
                            track.artist or "",
                            "",
                            _track_duration(track),
                        ),
                    )
                    child.setData(0, Qt.ItemDataRole.UserRole, self._expanded_id)
                    child.setData(0, Qt.ItemDataRole.UserRole + 1, row)
            self._expanded_id = None
            self.status.setText(f"{self._count} disc(s)")
        elif self._action == "write":
            self._load()
            if self._closing:
                super().reject()
            return
        else:
            assert isinstance(result.value, DiscRecord)
            if self._action == "apply":
                self.selected_record = result.value
                self.accept()
                return
            assert self.library is not None
            self._editor = LibraryEditDialog(self.library, result.value, self)
            if self._selected_track is not None:
                self._editor.tabs.setCurrentWidget(self._editor.tracks)
                self._editor.tracks.setCurrentCell(self._selected_track, 1)
            self._editor.setWindowModality(Qt.WindowModality.WindowModal)
            self._editor.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self._editor.finished.connect(self._edited)
            self._editor.show()
        if self._reload_pending and self._editor is None:
            self._load()
            return
        self._selection_changed()

    def _edited(self, result: int) -> None:
        editor, self._editor = self._editor, None
        if result == QDialog.DialogCode.Accepted and editor is not None:
            self.record_saved.emit(editor.record)
        if self._closing:
            super().reject()
        else:
            self._load()
