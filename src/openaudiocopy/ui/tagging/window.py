"""Explicit batch edits and a destination review before any files are changed."""

from dataclasses import replace
from pathlib import Path
from typing import cast

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.model import TaggedFile, TagPlan, TagResult
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.tagging.model import FieldEdit, TagEdit
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.id3 import id3_settings
from openaudiocopy.preferences.naming import naming_settings
from openaudiocopy.ui.editor.progress import WorkerProgress
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

from .artwork import ArtworkDialog
from .common_fields import CommonTagFields
from .values import TagValuesEditor

FIELDS = (
    "TITLE",
    "ARTIST",
    "ALBUM",
    "ALBUMARTIST",
    "COMPOSER",
    "TRACKNUMBER",
    "DISCNUMBER",
    "DATE",
    "GENRE",
    "COMMENT",
    "ISRC",
    "BARCODE",
)


class TagFilesDialog(TaskDialog):
    def __init__(
        self,
        paths: tuple[Path, ...],
        settings: Preferences,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.paths = paths
        self.files: tuple[TaggedFile, ...] = ()
        self.edits: dict[Path, TagEdit] = {}
        self._pending_common: dict[str, tuple[tuple[Path, ...], str]] = {}
        self._generic_stale = False
        self.plan: TagPlan | None = None
        self.batch_result: TagResult | None = None
        self.cues: tuple[Path, ...] = ()
        self._operation = "scan"
        self._dismissed = False
        self._artwork_dialog: ArtworkDialog | None = None
        self.setWindowTitle("Edit Tags and Filenames")
        self.resize(1080, 580)

        self.table = QTreeWidget()
        self.table.setHeaderLabels(
            ("File", "Title", "Artist", "Proposed path", "Changes")
        )
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        header = self.table.header()
        header.setStretchLastSection(False)
        for column, width in ((0, 150), (1, 110), (2, 120), (4, 100)):
            self.table.setColumnWidth(column, width)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        self.field = QComboBox()
        self.field.setEditable(True)
        self.field.addItems(FIELDS)
        self.action = QComboBox()
        self.action.addItems(("Keep existing values", "Replace values", "Remove field"))
        self.values = TagValuesEditor()
        self.current = QLabel("Select files to edit.")
        self.current.setWordWrap(True)
        self.set_field = QPushButton("Set field for selected files")
        self.artwork = QPushButton("Edit selected files' artwork…")
        self.reset = QPushButton("Discard selected files' changes")

        fields = QWidget()
        form = QFormLayout(fields)
        form.addRow("Field", self.field)
        form.addRow("Change", self.action)
        form.addRow(self.current)
        form.addRow(self.values)
        form.addRow(self.set_field)

        defaults = naming_settings(settings.snapshot)
        self.preferences = settings
        self.rename = QCheckBox("Rename files using tags")
        self.folder = QLineEdit(defaults.folder)
        self.filename = QLineEdit(defaults.track)
        self.replace_spaces = QCheckBox("Replace spaces with underscores")
        self.replace_spaces.setChecked(defaults.replace_spaces)
        self.root = QLineEdit()
        self.root.setPlaceholderText("Keep each file in its current folder")
        self.browse = QPushButton("Choose root folder…")
        self.choose_cues = QPushButton("Include CUE sheets…")
        self.cue_label = QLabel("No CUE sheets selected")
        self.cue_label.setWordWrap(True)
        self.naming_panel = QGroupBox("Filenames")
        naming = QFormLayout(self.naming_panel)
        naming.addRow(self.rename)
        naming.addRow("Root folder", self.root)
        naming.addRow("", self.browse)
        naming.addRow("Album folders", self.folder)
        naming.addRow("Filename", self.filename)
        naming.addRow(self.replace_spaces)
        naming.addRow(self.choose_cues)
        naming.addRow(self.cue_label)

        self.common = CommonTagFields()
        general = QWidget()
        general_layout = QVBoxLayout(general)
        general_layout.addWidget(self.common)
        general_layout.addStretch()
        self.pages = QTabWidget()
        self.pages.addTab(general, "Tags")
        self.pages.addTab(fields, "All fields")
        self.pages.addTab(self.naming_panel, "Filenames")
        self.fields_panel = QWidget()
        side = QVBoxLayout(self.fields_panel)
        side.setContentsMargins(0, 0, 0, 0)
        side.addWidget(self.pages, 1)
        side.addWidget(self.artwork)
        side.addWidget(self.reset)
        split = QSplitter()
        split.addWidget(self.table)
        split.addWidget(self.fields_panel)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)

        self.status = QLabel("Reading tags…")
        self.status.setWordWrap(True)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(90)
        self.details.hide()
        self.progress = QProgressBar()
        self.review = QPushButton("Review changes")
        self.apply = QPushButton("Apply reviewed changes")
        self.cancel = QPushButton("Cancel operation")
        self.close_button = QPushButton("Close")
        buttons = QHBoxLayout()
        for button in (self.review, self.apply, self.cancel, self.close_button):
            buttons.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addWidget(split, 1)
        layout.addWidget(self.details)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addLayout(buttons)

        self.worker_progress = WorkerProgress(self, self.update_progress)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.field.currentTextChanged.connect(self.selection_changed)
        self.common.edited.connect(self.change_common_field)
        self.common.editing_finished.connect(self.finish_common_fields)
        self.common.values_requested.connect(self.show_field_values)
        self.pages.currentChanged.connect(self.refresh_all_fields)
        self.action.currentIndexChanged.connect(self.action_changed)
        self.set_field.clicked.connect(self.change_field)
        self.artwork.clicked.connect(self.change_artwork)
        self.reset.clicked.connect(self.reset_edits)
        self.review.clicked.connect(self.prepare)
        self.apply.clicked.connect(self.apply_plan)
        self.cancel.clicked.connect(self.runner.cancel)
        self.close_button.clicked.connect(self.reject)
        self.browse.clicked.connect(self.choose_root)
        self.choose_cues.clicked.connect(self.include_cues)
        self.rename.toggled.connect(self.invalidate)
        self.replace_spaces.toggled.connect(self.invalidate)
        for field in (self.root, self.folder, self.filename):
            field.textChanged.connect(self.invalidate)
        self.controls()
        QTimer.singleShot(0, self, self.scan)

    def row_item(self, row: int) -> QTreeWidgetItem:
        item = self.table.topLevelItem(row)
        assert item is not None
        return item

    @property
    def busy(self) -> bool:
        return self.runner.busy or self._artwork_dialog is not None

    def selected_files(self) -> tuple[TaggedFile, ...]:
        rows = sorted(
            self.table.indexOfTopLevelItem(item) for item in self.table.selectedItems()
        )
        return tuple(self.files[row] for row in rows)

    def selection_changed(self) -> None:
        self._flush_common_fields()
        selected = self.selected_files()
        self.common.show_values(
            tuple(
                self.edits.get(file.path, TagEdit()).apply(file.metadata.tags).values
                for file in selected
            )
        )
        # Spaces are part of a tag name, including leading and trailing spaces.
        key = self.field.currentText().upper()
        lists = [
            tuple(
                value
                for name, value in self.edits.get(f.path, TagEdit())
                .apply(f.metadata.tags)
                .values
                if name == key
            )
            for f in selected
        ]
        same = bool(lists) and all(values == lists[0] for values in lists)
        self.current.setText(
            f"{len(selected)} selected · "
            + ("Values for selected files" if same else "Values differ between files")
        )
        self.values.set_values(lists[0] if same else ())
        self.action.setCurrentIndex(0)
        self.action_changed()
        self._generic_stale = False

    def show_field_values(self, name: str) -> None:
        self._flush_common_fields()
        self.field.setCurrentText(name)
        self.pages.setCurrentIndex(1)
        self.refresh_all_fields(1)

    def refresh_all_fields(self, page: int) -> None:
        if page == 1:
            self._flush_common_fields()
            if self._generic_stale:
                self.selection_changed()

    def change_common_field(self, name: str, value: str) -> None:
        if self.busy or self.batch_result:
            return
        paths = tuple(file.path for file in self.selected_files())
        self._pending_common[name] = (paths, value)
        if self.plan is not None:
            self.invalidate()
        self.status.setText("Unsaved changes")

    def finish_common_fields(self) -> None:
        if not self._flush_common_fields():
            self.selection_changed()
        self.refresh_all_fields(self.pages.currentIndex())

    def _flush_common_fields(self) -> bool:
        if not self._pending_common:
            return True
        pending, self._pending_common = self._pending_common, {}
        try:
            changes: dict[Path, TagEdit] = {}
            for name, (paths, value) in pending.items():
                change = FieldEdit(name, (value,))
                for path in paths:
                    old = changes.get(path, self.edits.get(path, TagEdit()))
                    fields = tuple(field for field in old.fields if field.name != name)
                    changes[path] = replace(old, fields=(*fields, change))
            self.update_edits(changes)
            if self.field.currentText().upper() in pending:
                self._generic_stale = True
        except ValueError as error:
            self.status.setText(str(error))
            return False
        return True

    def action_changed(self) -> None:
        self.values.setEnabled(self.action.currentIndex() == 1 and not self.busy)
        if self.action.currentIndex() == 1 and not self.values.values():
            self.values.add_value()
        self.set_field.setEnabled(bool(self.selected_files()) and not self.busy)

    def change_field(self) -> None:
        if self.busy or self.batch_result:
            return
        if not self._flush_common_fields():
            return
        key = self.field.currentText().upper()
        action = self.action.currentIndex()
        try:
            values = self.values.values() if action == 1 else ()
            change = FieldEdit(key, values)
            changes = {}
            for file in self.selected_files():
                old = self.edits.get(file.path, TagEdit())
                fields = tuple(f for f in old.fields if f.name != key)
                if action:
                    fields += (change,)
                changes[file.path] = replace(old, fields=fields)
            self.update_edits(changes)
            self.selection_changed()
        except ValueError as error:
            self.status.setText(str(error))

    def update_edits(self, changes: dict[Path, TagEdit]) -> None:
        # Validate the complete result for every file before changing any row.
        for file in self.files:
            change = changes.get(file.path)
            if change is not None:
                change.apply(file.metadata.tags)

        self.edits.update(changes)
        self.invalidate()
        self.refresh_rows()

    def reset_edits(self) -> None:
        self._pending_common.clear()
        for file in self.selected_files():
            self.edits.pop(file.path, None)
        self.invalidate()
        self.refresh_rows()
        self.selection_changed()

    def change_artwork(self) -> None:
        selected = self.selected_files()
        if not selected or self.busy:
            return
        first = selected[0]
        pictures = (
            self.edits.get(first.path, TagEdit()).apply(first.metadata.tags).pictures
        )
        dialog = ArtworkDialog(pictures, self)
        self._artwork_dialog = dialog
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.finished.connect(
            lambda result: self.artwork_finished(dialog, selected, result)
        )
        self.controls()
        dialog.show()

    def artwork_finished(
        self, dialog: ArtworkDialog, selected: tuple[TaggedFile, ...], result: int
    ) -> None:
        self._artwork_dialog = None
        try:
            if result == QDialog.DialogCode.Accepted and not self._closing:
                changes = {
                    file.path: replace(
                        self.edits.get(file.path, TagEdit()),
                        pictures=tuple(dialog.pictures),
                    )
                    for file in selected
                }
                self.update_edits(changes)
        except ValueError as error:
            self.status.setText(str(error))
        finally:
            dialog.deleteLater()
            if self._closing:
                self.reject()
            else:
                self.controls()

    def choose_root(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "Choose root folder", self.root.text()
        )
        if directory:
            self.root.setText(directory)

    def include_cues(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select CUE sheets to update", "", "CUE sheets (*.cue)"
        )
        if paths:
            self.cues = tuple(Path(path) for path in paths)
            self.cue_label.setText("; ".join(path.name for path in self.cues))
            self.invalidate()

    def invalidate(self) -> None:
        self.plan = None
        self.apply.setEnabled(False)
        if self.files and not self.busy:
            self.status.setText("Unsaved changes")
        for row in range(self.table.topLevelItemCount()):
            self.row_item(row).setText(3, "")
            self.row_item(row).setToolTip(3, "")
        self.details.clear()
        self.details.hide()

    def controls(self) -> None:
        available = not self.busy and self.batch_result is None and bool(self.files)
        self.fields_panel.setEnabled(available)
        self.naming_panel.setEnabled(available)
        self.review.setEnabled(available)
        self.apply.setEnabled(available and self.plan is not None)
        self.cancel.setVisible(self.busy)
        self.progress.setVisible(self.busy)
        self.action_changed()

    def update_progress(self, text: str, done: int, total: int) -> None:
        self.status.setText(text)
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    def scan(self) -> None:
        if self._closing or self._dismissed:
            return
        self.worker_progress.start()
        self.runner.start(
            lambda cancel: scan_files(self.paths, cancel, self.worker_progress.report)
        )
        self.controls()

    def prepare(self) -> None:
        if self.busy or self._closing or not self.files:
            return
        if not self._flush_common_fields():
            return
        naming = (
            NamingSettings(
                track=self.filename.text(),
                folder=self.folder.text(),
                replace_spaces=self.replace_spaces.isChecked(),
            )
            if self.rename.isChecked()
            else None
        )
        destination = (
            Path(self.root.text()).expanduser()
            if self.root.text() and naming is not None
            else None
        )
        edits = dict(self.edits)
        files, cues = self.files, self.cues
        self.plan = None
        self._operation = "review"
        self.worker_progress.start()
        id3 = id3_settings(self.preferences.snapshot)
        self.runner.start(
            lambda cancel: prepare_changes(
                files,
                edits,
                cancel,
                naming=naming,
                destination=destination,
                cue_paths=cues,
                progress=self.worker_progress.report,
                id3=id3,
            )
        )
        self.controls()

    def apply_plan(self) -> None:
        plan = self.plan
        if self.busy or self._closing or plan is None:
            return
        self._operation = "apply"
        self.committing = True
        self.worker_progress.start()
        self.runner.start(
            lambda cancel: apply_changes(plan, cancel, self.worker_progress.report)
        )
        self.controls()

    def refresh_rows(self) -> None:
        for row, file in enumerate(self.files):
            tags = self.edits.get(file.path, TagEdit()).apply(file.metadata.tags)
            item = self.row_item(row)
            for column, key in ((1, "TITLE"), (2, "ARTIST")):
                item.setText(column, "; ".join(v for k, v in tags.values if k == key))
            edit = self.edits.get(file.path, TagEdit())
            names = [field.name for field in edit.fields]
            if edit.pictures is not None:
                names.append("Artwork")
            item.setText(4, ", ".join(names) or "Unchanged")

    def task_finished(self, result: TaskResult) -> None:
        self.worker_progress.stop()
        if result.error or result.cancelled:
            self.status.setText(result.error or "Cancelled. Files were not changed.")
        elif self._operation == "scan":
            self.files = cast(tuple[TaggedFile, ...], result.value)
            keys = set(FIELDS)
            for file in self.files:
                item = QTreeWidgetItem(self.table, (file.path.name, "", "", "", ""))
                item.setToolTip(0, str(file.path))
                keys.update(name for name, _ in file.metadata.tags.values)
            self.field.addItems(sorted(keys - set(FIELDS)))
            self.table.selectAll()
            self.refresh_rows()
            self.status.setText("")
        elif isinstance(result.value, TagPlan):
            self.plan = result.value
            for row, change in enumerate(self.plan.files):
                self.row_item(row).setText(3, str(change.destination))
                self.row_item(row).setToolTip(3, str(change.destination))
            details = list(self.plan.warnings)
            details.extend(
                f"{change.original.path}\n  → {change.destination}"
                for change in self.plan.files
                if change.original.path != change.destination
            )
            details.extend(
                f"Update file references: {cue.path}" for cue in self.plan.cues
            )
            self.details.setPlainText("\n".join(details))
            self.details.setVisible(bool(details))
            self.status.setText("Review the changes and proposed paths, then Apply.")
        elif isinstance(result.value, TagResult):
            self.batch_result = result.value
            self.committing = False
            for row, file in enumerate(self.batch_result.files):
                self.row_item(row).setText(4, file.status)
            self.status.setText(
                "\n".join(
                    part
                    for part in (
                        self.batch_result.status,
                        self.batch_result.error,
                        self.batch_result.cleanup_warning,
                    )
                    if part
                )
            )
            completed = self.batch_result.status in ("Completed", "No changes")
            problem = bool(self.batch_result.error or self.batch_result.cleanup_warning)
            if self.batch_result.status in ("Failed", "Cancelled"):
                self.batch_result = None
                self.plan = None
            if self._closing:
                if problem:
                    callback = getattr(self.parent(), "show_cleanup_problem", None)
                    if callback is not None:
                        callback(self)
                else:
                    code = (
                        self.DialogCode.Accepted
                        if completed
                        else self.DialogCode.Rejected
                    )
                    self.done(code)
            self._closing = False
        self.controls()

    def reject(self) -> None:
        if self._artwork_dialog is not None:
            self._closing = True
            self._artwork_dialog.reject()
        else:
            super().reject()

    def done(self, result: int) -> None:
        if self.busy:
            self.reject()
            return
        self.worker_progress.stop()
        self._dismissed = True
        super().done(result)
