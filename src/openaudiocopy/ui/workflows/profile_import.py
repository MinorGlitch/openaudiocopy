"""Review native setting changes and explicitly assign imported drive presets."""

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
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.importing.model import ProfileImport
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

        self.keys: list[str] = []
        self.drive_rows: list[tuple[QCheckBox, QComboBox, QComboBox]] = []

        layout = QVBoxLayout(self)
        self.status = QLabel("Reading profile…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.import_outputs = QCheckBox("Import output presets")
        self.import_outputs.setEnabled(False)
        layout.addWidget(self.import_outputs)

        form = QFormLayout()
        self.name = QLineEdit(source.stem)
        form.addRow("Save as", self.name)

        self.overwrite = QCheckBox("Replace the existing profile with this name")
        self.overwrite.setVisible(False)
        form.addRow(self.overwrite)
        layout.addLayout(form)

        tabs = QTabWidget()
        self.settings = QTableWidget(0, 3)
        self.settings.setHorizontalHeaderLabels(["Setting", "Current", "Imported"])
        self.settings.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.settings.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tabs.addTab(self.settings, "Settings")

        drives_page = QWidget()
        drive_layout = QVBoxLayout(drives_page)
        drive_layout.addWidget(
            QLabel(
                "Choose which drive presets to save. "
                "Unassigned presets do not change a device."
            )
        )

        self.drives = QTableWidget(0, 3)
        self.drives.setHorizontalHeaderLabels(["Import", "Source drive", "Destination"])
        self.drives.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        drive_layout.addWidget(self.drives)
        tabs.addTab(drives_page, "Drives")

        self.notes = QTextEdit()
        self.notes.setReadOnly(True)
        tabs.addTab(self.notes, "Import notes")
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
            self.status.setText(str(error))
            self.save_button.setEnabled(False)
            return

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
        self.import_outputs.setEnabled(self.incoming.outputs is not None)
        self.import_outputs.setChecked(self.incoming.outputs is not None)
        if self.incoming.outputs is not None:
            self.import_outputs.setText(
                "Import output presets: "
                + ", ".join(
                    f"{p.name} ({codec_label(p.codec)})" for p in self.incoming.outputs
                )
            )
        self.keys = sorted(self.incoming.settings.values)
        self.settings.setRowCount(len(self.keys))

        for row, key in enumerate(self.keys):
            label = QTableWidgetItem(_setting_label(key))
            label.setCheckState(Qt.CheckState.Checked)
            self.settings.setItem(row, 0, label)
            self.settings.setItem(row, 1, QTableWidgetItem(str(self.base.get(key))))
            self.settings.setItem(
                row, 2, QTableWidgetItem(str(self.incoming.settings.values[key]))
            )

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

        self.notes.setPlainText(
            "\n\n".join(f"{note.field}: {note.message}" for note in self.incoming.notes)
            or "All provided preferences can be imported."
        )
        self.status.setText(
            "Review the selected settings. Import saves a native profile; "
            "load it from the profile list when ready."
        )
        self._target_changed()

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
    return "command line" if codec == "command" else codec.upper()
