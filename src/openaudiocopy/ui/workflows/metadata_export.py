"""Export disc information to files without changing the library.

Database → Export CD Information To writes the loaded disc; Export Whole
Database To writes every saved disc. DB Text files use the export line from
Database Options → Export.
"""

from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QFileDialog, QLabel, QPushButton, QVBoxLayout

from openaudiocopy.application.library_files import (
    export_db_text,
    export_library_db_text,
    export_metadata,
    saved_copy_crcs,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.identifiers import cddb_id
from openaudiocopy.library.export_lines import validate_export_line
from openaudiocopy.library.repository import Library
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class ExportFormat(StrEnum):
    TEXT = "text"
    DB_TEXT = "db-text"
    CSV = "csv"


_FILE_TYPES = {
    ExportFormat.TEXT: "CD information (*.txt)",
    ExportFormat.DB_TEXT: "DB text file (*.txt)",
    ExportFormat.CSV: "CD information (*.csv)",
}


def _same_file(destination: Path, library: Path) -> bool:
    return destination.resolve() == library.resolve() or (
        destination.exists() and library.exists() and destination.samefile(library)
    )


class _ExportDialog(TaskDialog):
    """Ask for a destination, then write it in a worker with progress and Cancel."""

    def __init__(
        self,
        controller: WindowController,
        *,
        title: str,
        default_name: str,
        file_type: str,
    ) -> None:
        super().__init__(controller.window)

        self.setWindowTitle(title)
        self.message = QLabel("Saving CD information…")
        self.button = QPushButton("Cancel")

        layout = QVBoxLayout(self)
        layout.addWidget(self.message)
        layout.addWidget(self.button)

        self.button.clicked.connect(self.reject)

        name, _ = QFileDialog.getSaveFileName(
            controller.window,
            title,
            default_name,
            file_type,
        )
        self.filename = name if not controller.window.closing else ""
        self.destination = Path(name)
        if self.filename and _same_file(
            self.destination, controller.persistence.library_location()
        ):
            raise ValueError("Choose a file other than the library")

    def start(self, write: Callable[[CancellationToken], object]) -> None:
        self.committing = True
        self.runner.start(write)

    def finished_message(self, result: TaskResult) -> str:
        del result
        return "CD information exported."

    def task_finished(self, result: TaskResult) -> None:
        self.committing = False

        if result.error:
            message = result.error
        elif result.cancelled:
            message = "Cancelled."
        else:
            message = self.finished_message(result)

        self.message.setText(message)
        self.button.setText("Close")

        if self._closing:
            self.reject()


class MetadataExportDialog(_ExportDialog):
    def __init__(
        self, controller: WindowController, *, export_format: ExportFormat
    ) -> None:
        drive = controller.audio_drive
        if drive is None:
            raise ValueError("Load a disc first")

        template = str(controller.settings.get("database/export_line"))
        if export_format == ExportFormat.DB_TEXT:
            validate_export_line(template)

        extension = "csv" if export_format == ExportFormat.CSV else "txt"
        super().__init__(
            controller,
            title="Export CD Information",
            default_name=f"CD information.{extension}",
            file_type=_FILE_TYPES[export_format],
        )
        if not self.filename:
            return

        record = record_from_disc(
            controller.disc, drive.layout, controller.window.cover.data
        )
        destination = self.destination

        if export_format != ExportFormat.DB_TEXT:
            csv_format = export_format == ExportFormat.CSV

            def write(cancel: CancellationToken) -> None:
                export_metadata((record,), destination, cancel, csv_format=csv_format)

            self.start(write)
            return

        # The loaded disc's full TOC, including any data track, gives its freedb
        # ID; the saved record holds audio tracks only.
        try:
            identifier: str | None = f"{cddb_id(drive.layout):08X}"
        except ValueError:
            identifier = None
        library_path = controller.persistence.library_location()

        def write_db_text(cancel: CancellationToken) -> None:
            copy_crcs = saved_copy_crcs(library_path, record)
            export_db_text(
                ((record, copy_crcs, identifier),),
                destination,
                template,
                cancel,
            )

        self.start(write_db_text)


class LibraryExportDialog(_ExportDialog):
    """EAC's Export Whole Database To → DB Text File."""

    def __init__(self, controller: WindowController) -> None:
        template = str(controller.settings.get("database/export_line"))
        validate_export_line(template)

        library_path = controller.persistence.library_location()
        if not library_path.exists():
            raise ValueError("No discs are saved in the library")

        super().__init__(
            controller,
            title="Export Whole Database",
            default_name="CDInfo.txt",
            file_type=_FILE_TYPES[ExportFormat.DB_TEXT],
        )
        if not self.filename:
            return

        destination = self.destination

        def write(cancel: CancellationToken) -> int:
            library = Library(library_path)
            return export_library_db_text(library, destination, template, cancel)

        self.start(write)

    def finished_message(self, result: TaskResult) -> str:
        count = result.value
        assert isinstance(count, int)
        return f"Exported {count} saved disc{'' if count == 1 else 's'}."


def _show(
    controller: WindowController,
    title: str,
    create: Callable[[], _ExportDialog],
) -> None:
    if controller.window.closing:
        return

    try:
        dialog = create()
    except (OSError, ValueError) as error:
        controller._message(title, str(error))
        return

    if dialog.filename:
        controller.window.show_dialog(dialog)
    else:
        dialog.deleteLater()


def show_metadata_export(
    controller: WindowController, *, export_format: ExportFormat
) -> None:
    _show(
        controller,
        "Export CD Information",
        lambda: MetadataExportDialog(controller, export_format=export_format),
    )


def show_library_export(controller: WindowController) -> None:
    _show(
        controller,
        "Export Whole Database",
        lambda: LibraryExportDialog(controller),
    )
