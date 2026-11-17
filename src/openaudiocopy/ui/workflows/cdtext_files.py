"""Import reviewed language blocks and export the current disc's CD-Text."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from openaudiocopy.application.cdtext_files import (
    CdtExport,
    cdt_field_choices,
    prepare_cdt,
    write_cdt,
)
from openaudiocopy.core.disc_metadata.cdtext import TextField
from openaudiocopy.core.disc_metadata.text_codes import CHARACTER_ENCODINGS, LANGUAGES
from openaudiocopy.ui.metadata_controller import show_metadata
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class CdtExportDialog(TaskDialog):
    def __init__(self, controller: WindowController) -> None:
        super().__init__(controller.window)
        self.controller = controller
        drive = controller.audio_drive
        if drive is None:
            raise ValueError("Load a disc first")
        self.record = record_from_disc(
            controller.disc, drive.layout, controller.window.cover.data
        )
        self.prepared: CdtExport | None = None
        self._pending_review = False
        self.setWindowTitle("Export CD-Text")
        self.resize(620, 440)

        self.language = QComboBox()
        for code, name in LANGUAGES:
            self.language.addItem(name, code)
        self.language.setCurrentIndex(self.language.findData(0x09))
        self.encoding = QComboBox()
        for code, name in CHARACTER_ENCODINGS:
            self.encoding.addItem(name, code)
        self.choices = cdt_field_choices(self.record)
        self.values = QTableWidget(len(self.choices), 2)
        self.values.setHorizontalHeaderLabels(("Field", "Value to export"))
        self.values.verticalHeader().hide()
        self.values.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.values.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.value_selectors: list[QComboBox] = []
        for row, choice in enumerate(self.choices):
            scope = "Album" if choice.track == 0 else f"Track {choice.track:02d}"
            label = QTableWidgetItem(f"{scope} · {choice.name.title()}")
            label.setFlags(label.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.values.setItem(row, 0, label)
            selector = QComboBox()
            selector.addItem("Choose a value…", None)
            for value in choice.values:
                selector.addItem(value, value)
            self.values.setCellWidget(row, 1, selector)
            self.value_selectors.append(selector)
        self.values.setVisible(bool(self.choices))
        self.values.setFixedHeight(
            min(
                180,
                self.values.horizontalHeader().height()
                + sum(self.values.rowHeight(row) for row in range(len(self.choices)))
                + 2 * self.values.frameWidth(),
            )
        )
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName("CD-Text export fields")
        self.notice = QLabel()
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setWordWrap(True)
        self.notice.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )
        self.save_button = QPushButton("Save…")
        self.save_button.setEnabled(False)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton(self.save_button, QDialogButtonBox.ButtonRole.ActionRole)

        form = QFormLayout()
        form.addRow("Language", self.language)
        form.addRow("Character set", self.encoding)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.values)
        layout.addWidget(self.preview, 1)
        layout.addWidget(self.notice)
        layout.addWidget(buttons)

        self.language.currentIndexChanged.connect(self._review)
        self.encoding.currentIndexChanged.connect(self._review)
        for selector in self.value_selectors:
            selector.currentIndexChanged.connect(self._review)
        self.save_button.clicked.connect(self._save)
        buttons.rejected.connect(self.reject)
        QTimer.singleShot(0, self, self._review)

    def done(self, result: int) -> None:
        if self.busy:
            self.reject()
            return
        self._closing = True
        super().done(result)

    def _review(self) -> None:
        if self._closing or self.controller.window.closing:
            return
        self.prepared = None
        self.save_button.setEnabled(False)
        if self.busy:
            self._pending_review = True
            self.runner.cancel()
            return
        self._pending_review = False
        record = self.record
        language = int(self.language.currentData())
        encoding = int(self.encoding.currentData())
        selections = tuple(
            TextField(choice.track, choice.name, value)
            for choice, selector in zip(self.choices, self.value_selectors, strict=True)
            if isinstance(value := selector.currentData(), str)
        )
        self.notice.setText("Preparing CD-Text…")
        self.runner.start(
            lambda cancel: prepare_cdt(
                record, language, encoding, cancel, selections=selections
            )
        )

    def _save(self) -> None:
        prepared = self.prepared
        if self.busy or prepared is None or self.controller.window.closing:
            return
        name, _filter = QFileDialog.getSaveFileName(
            self, "Export CD-Text", "CD information.cdt", "CD-Text (*.cdt)"
        )
        if not name or self.controller.window.closing or self._closing:
            return
        destination = Path(name)
        if destination.suffix.lower() != ".cdt":
            self.notice.setText("Choose a .cdt filename.")
            return
        library = self.controller.persistence.library_location()
        if destination.resolve() == library.resolve() or (
            destination.exists() and library.exists() and destination.samefile(library)
        ):
            self.notice.setText("Choose a file other than the library.")
            return

        self.committing = True
        self.save_button.setEnabled(False)
        self.language.setEnabled(False)
        self.encoding.setEnabled(False)
        self.values.setEnabled(False)
        self.notice.setText("Saving CD-Text…")
        self.runner.start(lambda cancel: write_cdt(prepared, destination, cancel))

    def task_finished(self, result: TaskResult) -> None:
        if self._pending_review and not self.committing:
            self._review()
            return
        if self.committing:
            self.committing = False
            if not result.error and not result.cancelled:
                self.accept()
                return
            self.language.setEnabled(True)
            self.encoding.setEnabled(True)
            self.values.setEnabled(True)
            self.save_button.setEnabled(self.prepared is not None)
        elif isinstance(result.value, CdtExport):
            self.prepared = result.value
            self.preview.setPlainText(
                "\n".join(
                    f"{'Album' if f.track == 0 else f'Track {f.track:02d}'}"
                    f" · {f.name}: {f.value}"
                    for f in result.value.block.fields
                )
            )
            self.notice.setText("\n".join(result.value.notices))
            self.save_button.setEnabled(True)
            return

        self.preview.clear()
        self.notice.setText(result.error or "Cancelled.")


def show_cdt_export(controller: WindowController) -> None:
    if controller.window.closing or controller.workspaces.busy:
        return
    try:
        dialog = CdtExportDialog(controller)
    except (OSError, ValueError) as error:
        controller._message("Export CD-Text", str(error))
        return
    drive = controller.audio_drive
    controller.window.show_dialog(
        dialog, media_id=drive.layout.media_id if drive is not None else None
    )


def show_cdt_import(controller: WindowController) -> None:
    if controller.window.closing or controller.workspaces.busy:
        return
    if controller.audio_drive is None:
        controller._message("Import CD-Text", "Load an audio source first.")
        return
    disc = controller.disc
    drive = controller.audio_drive
    name, _filter = QFileDialog.getOpenFileName(
        controller.window, "Import CD-Text", "", "CD-Text (*.cdt);;All files (*)"
    )
    if (
        not name
        or controller.window.closing
        or controller.disc is not disc
        or controller.audio_drive is not drive
    ):
        return
    show_metadata(controller.window, cdt_path=Path(name))
