"""Review native setting changes and explicitly assign imported drive presets."""

from collections import defaultdict
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.encoding.command_templates import template_for
from openaudiocopy.core.models.encoding import (
    BitrateMode,
    CommandSettings,
    FlacSettings,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
)
from openaudiocopy.importing.model import ImportNote, NoteKind, ProfileImport
from openaudiocopy.importing.profiles import (
    commit_profile,
    read_profile,
    target_fingerprint,
)
from openaudiocopy.preferences import ProfileStore
from openaudiocopy.preferences.model import DrivePreset
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


def _setting_label(key: str) -> str:
    return " / ".join(part.replace("_", " ").capitalize() for part in key.split("/"))


def _value_text(value: object) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if value is None or value == "":
        return "—"
    return str(value)


# The notes' sections, in the order they are shown.
NOTE_SECTIONS = (
    (NoteKind.REVIEW, "Needs your review"),
    (NoteKind.CHANGED, "Imported differently from EAC"),
    (NoteKind.OMITTED, "Not imported"),
)


class ProfileImportDialog(TaskDialog):
    def __init__(
        self,
        source: Path,
        store: ProfileStore,
        parent: QWidget | None = None,
        *,
        devices: tuple[tuple[str, str], ...] = (),
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Import Profile")
        self.resize(850, 600)

        self.store = store
        self.base = store.preferences.snapshot
        self.incoming: ProfileImport | None = None
        self.devices = devices

        self._saving = False
        self.saved_name: str | None = None
        self._fingerprint: str | None = None
        self._valid_name = False
        # The name error on show, so a valid name can put back what it replaced.
        self._name_error: str | None = None

        self.keys: list[str] = []
        self.drive_rows: list[tuple[QCheckBox, QComboBox, QComboBox]] = []

        layout = QVBoxLayout(self)
        self.status = QLabel("Reading profile…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        form = QFormLayout()
        self.name = QLineEdit(source.stem)
        form.addRow("Save as", self.name)

        self.overwrite = QCheckBox("Replace the existing profile with this name")
        self.overwrite.setVisible(False)
        form.addRow(self.overwrite)
        layout.addLayout(form)

        tabs = self.tabs = QTabWidget()
        self.settings = QTableWidget(0, 3)
        self.settings.setHorizontalHeaderLabels(["Setting", "Current", "Imported"])
        self.settings.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.settings.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tabs.addTab(self.settings, "Settings")

        presets_page = QWidget()
        presets_layout = QVBoxLayout(presets_page)
        self.import_outputs = QCheckBox("Import these output presets")
        self.import_outputs.setEnabled(False)
        self.outputs_replaced = QLabel()
        self.outputs_replaced.setWordWrap(True)
        self.presets = QTableWidget(0, 5)
        self.presets.setHorizontalHeaderLabels(
            ["Preset", "Encoder", "Options", "Program", "Folder"]
        )
        self.presets.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.presets.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        self.presets.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.presets.setWordWrap(True)
        presets_layout.addWidget(self.import_outputs)
        presets_layout.addWidget(self.outputs_replaced)
        presets_layout.addWidget(self.presets)
        tabs.addTab(presets_page, "Output presets")

        drives_page = QWidget()
        drive_layout = QVBoxLayout(drives_page)
        drive_layout.addWidget(
            QLabel(
                "Choose which drive presets to save. "
                "A preset assigned to a drive gives it these Drive Options "
                "when you load the profile. Unassigned presets change no drive."
            )
        )

        self.drives = QTableWidget(0, 3)
        self.drives.setHorizontalHeaderLabels(["Import", "Source drive", "Destination"])
        self.drives.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        drive_layout.addWidget(self.drives)
        tabs.addTab(drives_page, "Drives")

        # Each note once, grouped by what it asks of the user; the EAC
        # settings a note covers are listed under it.
        self.notes = QTreeWidget()
        self.notes.setHeaderHidden(True)
        self.notes.setWordWrap(True)
        self.notes.setUniformRowHeights(False)
        tabs.addTab(self.notes, "Notes")
        layout.addWidget(tabs)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        self.save_button = self.buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save_button.setText("Import Profile")
        self.save_button.setEnabled(False)

        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        self.name.textChanged.connect(self._target_changed)
        self.overwrite.toggled.connect(self._enable_save)

        self.runner.start(lambda _token: read_profile(source))

    def _target_changed(self) -> None:
        self._valid_name = False
        self.overwrite.setChecked(False)

        try:
            self._fingerprint = target_fingerprint(self.store, self.name.text())
        except (ValueError, OSError) as error:
            self._name_error = str(error)
            self.status.setText(self._name_error)
            self.save_button.setEnabled(False)
            return

        if self._name_error is not None and self.status.text() == self._name_error:
            self.status.setText(self._ready_text())
        self._name_error = None
        self.overwrite.setVisible(self._fingerprint is not None)
        self._valid_name = True
        self._enable_save()

    def _enable_save(self) -> None:
        self.save_button.setEnabled(
            self.incoming is not None
            and self._valid_name
            and not self.busy
            and (self._fingerprint is None or self.overwrite.isChecked())
        )

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled:
            self.status.setText(result.error or "Import cancelled.")
            self._saving = False
            self.committing = False
            self.name.setEnabled(True)
            self._enable_save()
            return

        if self._saving:
            self.saved_name = self.name.text()
            self.incoming = None
            self.settings.setRowCount(0)
            self.drives.setRowCount(0)
            self.drive_rows.clear()
            self.accept()
            return

        assert isinstance(result.value, ProfileImport)

        self.incoming = result.value
        self._show_presets(self.incoming.outputs)
        self.keys = sorted(self.incoming.settings.values)
        self.settings.setRowCount(len(self.keys))

        for row, key in enumerate(self.keys):
            label = QTableWidgetItem(_setting_label(key))
            label.setCheckState(Qt.CheckState.Checked)
            self.settings.setItem(row, 0, label)
            current = _value_text(self.base.get(key))
            imported = _value_text(self.incoming.settings.values[key])
            self.settings.setItem(row, 1, QTableWidgetItem(current))
            self.settings.setItem(row, 2, QTableWidgetItem(imported))

        self.drives.setRowCount(len(self.incoming.drives))

        for row, candidate in enumerate(self.incoming.drives):
            use = QCheckBox("Save")
            use.setChecked(not bool(candidate.possible_names))

            source = QComboBox()

            if candidate.possible_names:
                source.addItem("Choose source drive…", None)

                for name in candidate.possible_names:
                    source.addItem(name, name)
            else:
                source.addItem(candidate.name, candidate.name)

            destination = QComboBox()
            destination.addItem("Unassigned preset", None)

            for identifier, name in self.devices:
                destination.addItem(name, identifier)

            self.drives.setCellWidget(row, 0, use)
            self.drives.setCellWidget(row, 1, source)
            self.drives.setCellWidget(row, 2, destination)
            self.drive_rows.append((use, source, destination))

        self._show_notes(self.incoming.notes)
        self.tabs.setTabText(0, f"Settings ({len(self.keys)})")
        self.tabs.setTabText(2, f"Drives ({len(self.incoming.drives)})")
        self.status.setText(self._ready_text())
        self._target_changed()

    def _ready_text(self) -> str:
        if self.incoming is None:
            return "Reading profile…"
        return (
            "Review the selected settings. Import saves a native profile; "
            "load it from the profile list when ready."
        )

    def _show_presets(self, outputs: tuple[OutputPreset, ...] | None) -> None:
        self.import_outputs.setEnabled(outputs is not None)
        self.import_outputs.setChecked(outputs is not None)
        if outputs is None:
            self.outputs_replaced.setText(
                "The profile has no output presets; the current ones are kept."
            )
            self.tabs.setTabText(1, "Output presets (0)")
            return
        current = ", ".join(p.name for p in self.store.preferences.output_presets)
        self.outputs_replaced.setText(
            f"They replace this profile's output presets ({current or 'none'})."
        )
        self.presets.setRowCount(len(outputs))
        for row, preset in enumerate(outputs):
            values = (
                preset.name,
                codec_label(preset.codec),
                preset_options(preset),
                preset.executable or "Bundled",
                preset.folder or "Album folder",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.presets.setItem(row, column, item)
        self.presets.resizeRowsToContents()
        self.tabs.setTabText(1, f"Output presets ({len(outputs)})")

    def _show_notes(self, notes: tuple[ImportNote, ...]) -> None:
        self.notes.clear()
        review = 0
        for kind, title in NOTE_SECTIONS:
            grouped: dict[str, list[str]] = defaultdict(list)
            for note in notes:
                if note.kind == kind and note.field not in grouped[note.message]:
                    grouped[note.message].append(note.field)
            if not grouped:
                continue
            count = sum(len(fields) for fields in grouped.values())
            if kind == NoteKind.REVIEW:
                review = count
            section = QTreeWidgetItem([f"{title} ({count})"])
            font = section.font(0)
            font.setBold(True)
            section.setFont(0, font)
            self.notes.addTopLevelItem(section)
            for message, fields in grouped.items():
                item = QTreeWidgetItem([f"{message} ({len(fields)})"])
                item.setToolTip(0, message)
                section.addChild(item)
                for field in sorted(fields, key=str.casefold):
                    item.addChild(QTreeWidgetItem([field]))
                # Long lists of omitted settings stay folded.
                item.setExpanded(kind != NoteKind.OMITTED or len(fields) <= 3)
            section.setExpanded(True)
        if not notes:
            self.notes.addTopLevelItem(
                QTreeWidgetItem(["All provided preferences can be imported."])
            )
        self.tabs.setTabText(3, f"Notes ({review} to review)" if review else "Notes")

    def _save(self) -> None:
        if self.incoming is None or self.busy:
            return

        try:
            selected = [
                key
                for row, key in enumerate(self.keys)
                if (item := self.settings.item(row, 0)) is not None
                and item.checkState() == Qt.CheckState.Checked
            ]
            presets = []

            for candidate, (use, source, destination) in zip(
                self.incoming.drives,
                self.drive_rows,
                strict=True,
            ):
                if not use.isChecked():
                    continue

                name = source.currentData()
                if not isinstance(name, str):
                    raise ValueError(
                        "Choose the source name for every selected drive record."
                    )

                presets.append(
                    DrivePreset(name, candidate.settings, destination.currentData())
                )

            assigned = [
                drive.device_id for drive in presets if drive.device_id is not None
            ]
            if len(set(assigned)) != len(assigned):
                raise ValueError("Assign at most one preset to each destination drive.")

            if self._fingerprint is not None and not self.overwrite.isChecked():
                raise ValueError("Confirm replacement of the existing profile.")
        except ValueError as error:
            self.status.setText(str(error))
            return

        incoming, name, fingerprint = self.incoming, self.name.text(), self._fingerprint
        include_outputs = self.import_outputs.isChecked()
        self._saving = True
        self.committing = True
        self.save_button.setEnabled(False)
        self.name.setEnabled(False)
        self.status.setText("Saving native profile…")
        self.runner.start(
            lambda token: (
                token.check(),
                commit_profile(
                    self.store,
                    name,
                    self.base,
                    incoming,
                    selected,
                    presets,
                    fingerprint,
                    include_outputs=include_outputs,
                ),
            )
        )


def codec_label(codec: str) -> str:
    return "Command line" if codec == "command" else codec.upper()


def preset_options(preset: OutputPreset) -> str:
    """What the preset encodes with, in a line."""
    settings = preset.settings
    if isinstance(settings, CommandSettings):
        template = template_for(settings.scheme).name
        return f"{template}, .{settings.extension}: {settings.arguments}"
    if isinstance(settings, FlacSettings):
        return f"Compression level {settings.compression}"
    if isinstance(settings, Mp3Settings):
        if settings.mode == BitrateMode.VBR:
            return f"VBR quality {settings.vbr_quality}"
        return f"{settings.mode.value.upper()} {settings.bitrate_kbps} kbps"
    if isinstance(settings, OpusSettings):
        mode = {"constrained": "Constrained VBR"}.get(
            settings.mode.value, settings.mode.value.upper()
        )
        return f"{mode} {settings.bitrate_kbps} kbps"
    return ""
