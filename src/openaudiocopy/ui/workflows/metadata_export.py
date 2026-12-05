"""Export disc information to files without changing the library.

Database → Export CD Information To writes the loaded disc; Export Whole
Database To writes every saved disc. DB Text files use the export line from
Database Options → Export. CDPLAYER.INI has a fixed place, so it is written
without asking for a file.
"""

from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QFileDialog, QLabel, QPushButton, QVBoxLayout

from openaudiocopy.application.cdplayer_ini import (
    layout_key,
    library_entries,
    record_entry,
    write_cdplayer_ini,
)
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
    CDPLAYER_INI = "cdplayer-ini"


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
        destination: Path | None = None,
    ) -> None:
        super().__init__(controller.window)

        self.setWindowTitle(title)
        self.message = QLabel("Saving CD information…")
        self.button = QPushButton("Cancel")

        layout = QVBoxLayout(self)
        layout.addWidget(self.message)
        layout.addWidget(self.button)

        self.button.clicked.connect(self.reject)

        # A fixed destination, such as CDPLAYER.INI, is written without asking.
        self.fixed = destination is not None
        if destination is not None:
            self.filename = str(destination)
            self.destination = destination
            return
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
        if self.fixed:
            return f"CD information written to {self.destination}."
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
        if export_format == ExportFormat.CDPLAYER_INI:
            self._export_cdplayer_ini(controller)
            return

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

    def _export_cdplayer_ini(self, controller: WindowController) -> None:
        drive = controller.audio_drive
        assert drive is not None
        destination = controller.persistence.cdplayer_ini_location()
        super().__init__(
            controller,
            title="Export CD Information",
            default_name="",
            file_type="",
            destination=destination,
        )

        # The key and the track positions come from the whole TOC, so a data
        # track keeps its place as it does in Windows CD Player.
        record = record_from_disc(controller.disc, drive.layout, b"")
        entry = record_entry(record, [track.number for track in drive.layout.tracks])
        key = layout_key(drive.layout)

        def write(cancel: CancellationToken) -> int:
            return write_cdplayer_ini(destination, ((key, entry),), cancel)

        self.start(write)


class LibraryExportDialog(_ExportDialog):
    """EAC's Export Whole Database To → DB Text File."""

    def __init__(
        self,
        controller: WindowController,
        *,
        export_format: ExportFormat = ExportFormat.DB_TEXT,
    ) -> None:
        library_path = controller.persistence.library_location()
        if not library_path.exists():
            raise ValueError("No discs are saved in the library")
        if export_format == ExportFormat.CDPLAYER_INI:
            destination = controller.persistence.cdplayer_ini_location()
            super().__init__(
                controller,
                title="Export Whole Database",
                default_name="",
                file_type="",
                destination=destination,
            )

            def write_entries(cancel: CancellationToken) -> int:
                entries = library_entries(Library(library_path), cancel)
                return write_cdplayer_ini(destination, entries, cancel)

            self.start(write_entries)
            return

        template = str(controller.settings.get("database/export_line"))
        validate_export_line(template)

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
        message = f"Exported {count} saved disc{'' if count == 1 else 's'}"
        if self.fixed:
            return f"{message} to {self.destination}."
        return f"{message}."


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


def show_library_export(
    controller: WindowController,
    *,
    export_format: ExportFormat = ExportFormat.DB_TEXT,
) -> None:
    _show(
        controller,
        "Export Whole Database",
        lambda: LibraryExportDialog(controller, export_format=export_format),
    )
