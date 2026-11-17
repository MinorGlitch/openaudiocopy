"""Library import review. Parsing and transactions run outside the GUI thread."""

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import (
    QAbstractItemModel,
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    Qt,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QProgressBar,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.importing.database import prepare_database
from openaudiocopy.importing.model import ImportNote
from openaudiocopy.library.merge import MergeMode
from openaudiocopy.library.repository import CommitResult, Library, PreviewItem
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

_LABELS = {
    MergeMode.FILL_MISSING: "Fill missing information",
    MergeMode.USE_IMPORTED: "Use imported information",
    MergeMode.SEPARATE: "Import as a separate disc",
    MergeMode.SKIP: "Skip",
}
_ROOT = QModelIndex()


@dataclass(frozen=True, slots=True)
class _Review:
    library: Library
    items: tuple[PreviewItem, ...]
    notes: tuple[ImportNote, ...]


class ImportTableModel(QAbstractTableModel):
    def __init__(self, items: tuple[PreviewItem, ...], parent: QWidget) -> None:
        super().__init__(parent)

        self.items = items
        self.choices: dict[int, MergeMode] = {
            index: MergeMode.FILL_MISSING
            for index, item in enumerate(items)
            if not item.identity_conflict
        }

    def rowCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent: QModelIndex | QPersistentModelIndex = _ROOT) -> int:
        return 0 if parent.isValid() else 5

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self.items):
            return None

        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            return None

        item = self.items[index.row()]
        if item.identity_conflict:
            match = "Needs identity review"
        elif item.target:
            match = "Existing disc"
        else:
            match = "New disc"

        return (
            item.source.metadata.artist or "",
            item.source.metadata.title or "",
            len(item.source.tracks),
            match,
            _LABELS[self.choices[index.row()]]
            if index.row() in self.choices
            else "Choose…",
        )[index.column()]

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if (
            orientation == Qt.Orientation.Horizontal
            and role == Qt.ItemDataRole.DisplayRole
        ):
            return ("Artist", "Album", "Tracks", "Match", "Import choice")[section]

        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        flags = super().flags(index)
        return flags | Qt.ItemFlag.ItemIsEditable if index.column() == 4 else flags

    def setData(
        self,
        index: QModelIndex | QPersistentModelIndex,
        value: object,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if (
            role != Qt.ItemDataRole.EditRole
            or not index.isValid()
            or index.column() != 4
            or not isinstance(value, MergeMode)
        ):
            return False

        if self.items[index.row()].identity_conflict and value not in (
            MergeMode.SEPARATE,
            MergeMode.SKIP,
        ):
            return False

        self.choices[index.row()] = value
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole])
        return True


class _DecisionDelegate(QStyledItemDelegate):
    def createEditor(
        self,
        parent: QWidget,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> QWidget:
        combo = QComboBox(parent)
        model = index.model()

        assert isinstance(model, ImportTableModel)

        item = model.items[index.row()]
        choices = (
            (MergeMode.SEPARATE, MergeMode.SKIP)
            if item.identity_conflict
            else tuple(MergeMode)
        )

        for choice in choices:
            combo.addItem(_LABELS[choice], choice)

        return combo

    def setEditorData(
        self, editor: QWidget, index: QModelIndex | QPersistentModelIndex
    ) -> None:
        assert isinstance(editor, QComboBox)

        model = index.model()

        assert isinstance(model, ImportTableModel)

        editor.setCurrentIndex(max(0, editor.findData(model.choices.get(index.row()))))

    def setModelData(
        self,
        editor: QWidget,
        model: QAbstractItemModel,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        assert isinstance(editor, QComboBox)

        model.setData(index, MergeMode(editor.currentData()), Qt.ItemDataRole.EditRole)


class DatabaseImportDialog(TaskDialog):
    def __init__(
        self, source: Path, library_path: Path, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Import EAC Database")
        self.resize(880, 580)
        self.library: Library | None = None
        self.model: ImportTableModel | None = None
        self.import_result: CommitResult | None = None

        layout = QVBoxLayout(self)
        self.status = QLabel("Reading database…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        layout.addWidget(self.progress)

        self.table = QTableView()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        self.table.setItemDelegateForColumn(4, _DecisionDelegate(self.table))
        layout.addWidget(self.table, 2)

        self.details = QTextEdit()
        self.details.setReadOnly(True)
        self.notes = QTextEdit()
        self.notes.setReadOnly(True)
        self.information = QTabWidget()
        self.information.addTab(self.details, "Selected disc")
        self.information.addTab(self.notes, "Import notes")
        layout.addWidget(self.information, 1)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.import_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.import_button.setText("Import")
        self.import_button.setEnabled(False)
        self.buttons.accepted.connect(self._commit)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        def prepare(token: CancellationToken) -> _Review:
            imported = prepare_database(source, token)
            library = Library(library_path)
            return _Review(
                library, library.preview(imported.records, token), imported.notes
            )

        self.runner.start(prepare)

    def task_finished(self, result: TaskResult) -> None:
        self.progress.hide()

        if result.error or result.cancelled:
            self.status.setText(result.error or "Import cancelled.")
            self.committing = False
            self.import_button.setEnabled(False)
            return

        if self.committing:
            assert isinstance(result.value, CommitResult)

            self.import_result = result.value
            self.table.setModel(None)

            if self.model is not None:
                self.model.items = ()
                self.model.deleteLater()
                self.model = None

            self.accept()
            return

        assert isinstance(result.value, _Review)

        self.library = result.value.library
        self.model = ImportTableModel(result.value.items, self)
        self.table.setModel(self.model)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.table.selectionModel().currentRowChanged.connect(self._show_details)
        self.model.dataChanged.connect(self._update_status)
        self.notes.setPlainText(
            "\n".join(f"{note.field}: {note.message}" for note in result.value.notes)
        )
        self.information.setTabText(1, f"Import notes ({len(result.value.notes)})")
        self._update_status()

        if self.model.items:
            self.table.selectRow(0)

    def _update_status(self) -> None:
        if self.model is None:
            return

        unresolved = len(self.model.items) - len(self.model.choices)
        self.status.setText(
            f"{len(self.model.items)} discs · {unresolved} need an import choice"
        )
        self.import_button.setEnabled(
            bool(self.model.items) and not unresolved and not self.busy
        )

    def _show_details(self, current: QModelIndex) -> None:
        if self.model is None or not current.isValid():
            return

        item = self.model.items[current.row()]
        text = "\n\n".join(
            f"{conflict.field}\nCurrent: {conflict.existing}\n"
            f"Imported: {conflict.incoming}"
            for conflict in item.conflicts
        )
        self.details.setPlainText(
            text
            or (
                "An external ID or another incoming row matches, "
                "but a unique disc identity "
                "was not established. Import separately or skip."
                if item.identity_conflict
                else "No conflicting nonempty information."
            )
        )

        if item.source.checksums:
            self.details.append(
                f"\n{len(item.source.checksums)} historical checksum values "
                "will be preserved. "
                "Imported history does not verify a new rip."
            )

    def _commit(self) -> None:
        if (
            self.model is None
            or self.busy
            or len(self.model.choices) != len(self.model.items)
        ):
            return

        items, choices = self.model.items, dict(self.model.choices)
        library = self.library

        assert library is not None

        self.committing = True
        self.table.setEnabled(False)
        self.import_button.setEnabled(False)
        self.status.setText(
            "Saving library. Cancellation rolls back uncommitted changes…"
        )
        self.progress.show()
        self.runner.start(lambda token: library.commit(items, choices, token))
