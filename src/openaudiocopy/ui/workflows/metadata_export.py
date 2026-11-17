"""Export current disc information without changing the library."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QFileDialog, QLabel, QPushButton, QVBoxLayout

from openaudiocopy.application.library_files import export_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class MetadataExportDialog(TaskDialog):
    def __init__(self, controller: WindowController, *, csv_format: bool) -> None:
        super().__init__(controller.window)
        self.setWindowTitle("Export CD Information")
        self.message = QLabel("Saving CD information…")
        self.button = QPushButton("Cancel")
        layout = QVBoxLayout(self)
        layout.addWidget(self.message)
        layout.addWidget(self.button)
        self.button.clicked.connect(self.reject)

        drive = controller.audio_drive
        if drive is None:
            raise ValueError("Load a disc first")
        record = record_from_disc(
            controller.disc, drive.layout, controller.window.cover.data
        )
        extension = "csv" if csv_format else "txt"
        name, _ = QFileDialog.getSaveFileName(
            controller.window,
            "Export CD Information",
            f"CD information.{extension}",
            f"CD information (*.{extension})",
        )
        self.filename = name if not controller.window.closing else ""
        if not self.filename:
            return
        destination = Path(name)
        library = controller.persistence.library_location()
        if destination.resolve() == library.resolve() or (
            destination.exists() and library.exists() and destination.samefile(library)
        ):
            raise ValueError("Choose a file other than the library")

        def write(cancel: CancellationToken) -> None:
            export_metadata((record,), destination, cancel, csv_format=csv_format)

        self.committing = True
        self.runner.start(write)

    def task_finished(self, result: TaskResult) -> None:
        self.committing = False
        self.message.setText(
            result.error
            or ("Cancelled." if result.cancelled else "CD information exported.")
        )
        self.button.setText("Close")
        if self._closing:
            self.reject()


def show_metadata_export(controller: WindowController, *, csv_format: bool) -> None:
    if controller.window.closing:
        return
    try:
        dialog = MetadataExportDialog(controller, csv_format=csv_format)
    except (OSError, ValueError) as error:
        controller._message("Export CD Information", str(error))
        return
    if dialog.filename:
        controller.window.show_dialog(dialog)
    else:
        dialog.deleteLater()
