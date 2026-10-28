"""File dialogs and persistence workflows, kept out of the audio controller."""

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from openaudiocopy.library.model import DiscRecord
from openaudiocopy.preferences import ProfileStore
from openaudiocopy.ui.storage import library_directory
from openaudiocopy.ui.workflows.database_import import DatabaseImportDialog
from openaudiocopy.ui.workflows.library import LibraryDialog
from openaudiocopy.ui.workflows.profile_import import ProfileImportDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.main_window import MainWindow


class PersistenceController:
    def __init__(
        self,
        window: MainWindow,
        profiles: ProfileStore,
        refresh_profiles: Callable[[str], None],
        apply_record: Callable[[DiscRecord], None],
        library_path: Path | None = None,
    ) -> None:
        self.window = window
        self.profiles = profiles
        self.refresh_profiles = refresh_profiles
        self.apply_record = apply_record
        self.library_path = library_path

    def library_location(self) -> Path:
        return self.library_path or library_directory() / "library.sqlite"

    def _error(self, error: Exception) -> None:
        self.window.show_dialog(
            QMessageBox(
                QMessageBox.Icon.Warning,
                "Library",
                str(error),
                QMessageBox.StandardButton.Ok,
                self.window,
            )
        )

    def import_profile(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            "Import Profile",
            "",
            "Profiles (*.cfg *.cfd *.cfe *.cfw *.cfc)",
        )
        if not path:
            return

        drive = self.window.controller.audio_drive
        devices = (
            ((drive.info.identifier, drive.info.name),) if drive is not None else ()
        )
        dialog = ProfileImportDialog(
            Path(path), self.profiles, self.window, devices=devices
        )

        def finished(result: int) -> None:
            if result == QDialog.DialogCode.Accepted and dialog.saved_name is not None:
                self.refresh_profiles(dialog.saved_name)

        dialog.finished.connect(finished)
        self.window.show_dialog(dialog)

    def import_database(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self.window,
            "Import EAC Database",
            "",
            "EAC library (*.sdf)",
        )
        if not path:
            return

        try:
            path_to_library = self.library_location()
        except OSError as error:
            self._error(error)
            return

        dialog = DatabaseImportDialog(Path(path), path_to_library, self.window)

        def finished(result: int) -> None:
            if result != QDialog.DialogCode.Accepted or dialog.import_result is None:
                return

            summary = dialog.import_result
            message = (
                f"Added {summary.added}; updated {summary.updated}; "
                f"unchanged {summary.unchanged}; skipped {summary.skipped}."
            )
            self.window.profiles.status.setText(message)

        dialog.finished.connect(finished)
        self.window.show_dialog(dialog)

    def browse_database(self) -> None:
        try:
            path_to_library = self.library_location()
        except OSError as error:
            self._error(error)
            return

        dialog = LibraryDialog(
            path_to_library,
            self.window,
            can_apply=bool(self.window.controller.disc.tracks),
        )

        def finished(result: int) -> None:
            if (
                result == QDialog.DialogCode.Accepted
                and dialog.selected_record is not None
            ):
                record = dialog.selected_record
                QTimer.singleShot(0, lambda: self.apply_record(record))

        dialog.finished.connect(finished)
        self.window.show_dialog(dialog)
