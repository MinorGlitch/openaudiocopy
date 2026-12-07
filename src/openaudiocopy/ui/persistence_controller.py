"""File dialogs and persistence workflows, kept out of the audio controller."""

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QWidget

from openaudiocopy.application.cdplayer_ini import FILE_NAME, cdplayer_ini_location
from openaudiocopy.application.drive_presets import preset_key
from openaudiocopy.importing.eac.locations import (
    database_start,
    eac_folder,
    profile_start,
)
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.query import LibraryRow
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

    def cdplayer_ini_location(self) -> Path:
        """The virtual workspace keeps its own CDPLAYER.INI beside its library."""
        controller = self.window.controller
        if controller.virtual_workspace is not None:
            return controller.virtual_workspace.library_path.parent / FILE_NAME
        assert controller.settings.path is not None
        return cdplayer_ini_location(controller.settings.path.parent)

    def open_app_folder(self, folder: Literal["settings", "library", "cache"]) -> None:
        controller = self.window.controller

        try:
            if folder == "settings":
                assert controller.settings.path is not None
                path = controller.settings.path.parent
            elif folder == "library":
                path = self.library_location().parent
            else:
                path = controller.resources.cache.path.parent

            path = path.absolute()
            path.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                raise OSError(f"Could not open folder: {path}")
        except OSError as error:
            self._error(error, title="App Data")

    def _error(self, error: Exception, *, title: str = "Library") -> None:
        self.window.show_dialog(
            QMessageBox(
                QMessageBox.Icon.Warning,
                title,
                str(error),
                QMessageBox.StandardButton.Ok,
                self.window,
            )
        )

    def import_profile(
        self,
        parent: QWidget | None = None,
        report: Callable[[str], None] | None = None,
    ) -> None:
        """Import a profile file; the setup wizard passes itself and a status line."""
        owner = parent or self.window
        path, _ = QFileDialog.getOpenFileName(
            owner,
            "Import Profile",
            profile_start(eac_folder()),
            "Profiles (*.cfg *.cfd *.cfe *.cfw *.cfc)",
        )
        if not path:
            return

        # A preset assigned to the selected drive gives it its values when the
        # profile is loaded; see application/drive_presets.py.
        controller = self.window.controller
        drive = controller.audio_drive
        identity = controller.drive_identity
        devices = (
            ((preset_key(identity), drive.info.name),)
            if drive is not None and identity is not None
            else ()
        )
        dialog = ProfileImportDialog(Path(path), self.profiles, owner, devices=devices)

        def finished(result: int) -> None:
            if result == QDialog.DialogCode.Accepted and dialog.saved_name is not None:
                self.refresh_profiles(dialog.saved_name)
                if report is not None:
                    report(f"Imported the profile {dialog.saved_name}.")

        dialog.finished.connect(finished)
        self.window.show_dialog(dialog)

    def batch_metadata(
        self,
        selected: tuple[LibraryRow, ...] = (),
        *,
        browser: LibraryDialog | None = None,
    ) -> None:
        from openaudiocopy.application.metadata_artwork import metadata_artwork
        from openaudiocopy.ui.metadata_controller import (
            configured_metadata_services,
            remember_gd3_sign_in,
            saved_gd3_account,
        )
        from openaudiocopy.ui.metadata_login import GD3Login
        from openaudiocopy.ui.workflows.metadata_batch import MetadataBatchDialog

        controller = self.window.controller
        if self.window.closing:
            return
        path = self.library_location()
        dialog = MetadataBatchDialog(
            path,
            configured_metadata_services(controller),
            metadata_artwork(controller.resources),
            self.window,
            selected=selected,
            provider=str(controller.settings.get("metadata/provider/name")),
            offline=bool(controller.settings.get("metadata/provider/offline")),
        )

        def sign_in() -> None:
            if dialog.busy or self.window.closing:
                return
            login = GD3Login(dialog, username=saved_gd3_account(controller)[0])

            def signed_in() -> None:
                if self.window.closing or path != self.library_location():
                    return
                remember_gd3_sign_in(controller, login.credentials)
                dialog.services = configured_metadata_services(controller)
                if dialog._review is not None and dialog._review_job is not None:
                    from openaudiocopy.application.metadata_batch import (
                        ReviewedMetadataService,
                    )

                    assert dialog.store is not None
                    job = dialog._review_job
                    dialog._review.service = ReviewedMetadataService(
                        dialog.services[job.provider], dialog.store, job
                    )

            login.accepted.connect(signed_in)
            self.window.show_dialog(login)

        def finished(_result: int) -> None:
            if browser is not None and not self.window.closing:
                browser.refresh()

        dialog.account_requested.connect(sign_in)
        dialog.finished.connect(finished)
        self.window.show_dialog(dialog)

    def import_database(
        self,
        parent: QWidget | None = None,
        report: Callable[[str], None] | None = None,
    ) -> None:
        """Import EAC's CD database; the setup wizard passes itself and a status."""
        owner = parent or self.window
        path, _ = QFileDialog.getOpenFileName(
            owner,
            "Import EAC Database",
            database_start(eac_folder()),
            "EAC library (*.sdf)",
        )
        if not path:
            return

        try:
            path_to_library = self.library_location()
        except OSError as error:
            self._error(error)
            return

        dialog = DatabaseImportDialog(Path(path), path_to_library, owner)

        def finished(result: int) -> None:
            if result != QDialog.DialogCode.Accepted or dialog.import_result is None:
                return

            summary = dialog.import_result
            message = (
                f"Added {summary.added}; updated {summary.updated}; "
                f"unchanged {summary.unchanged}; skipped {summary.skipped}."
            )
            self.window.profiles.status.setText(message)
            if report is not None:
                report(f"Imported the EAC database. {message}")

        dialog.finished.connect(finished)
        self.window.show_dialog(dialog)

    def browse_database(self) -> None:
        if self.window.closing:
            return
        try:
            path_to_library = self.library_location()
        except OSError as error:
            self._error(error)
            return

        controller = self.window.controller
        disc = controller.disc
        drive = controller.audio_drive
        insertion = (
            (drive.info.identifier, drive.layout.media_id)
            if drive is not None
            else None
        )
        dialog = LibraryDialog(
            path_to_library,
            self.window,
            can_apply=bool(disc.tracks),
        )

        def apply_selected(record: DiscRecord) -> None:
            if self.window.closing or controller.disc is not disc:
                return
            current = controller.audio_drive
            current_insertion = (
                (current.info.identifier, current.layout.media_id)
                if current is not None
                else None
            )
            if (
                current_insertion != insertion
                or self.library_location() != path_to_library
            ):
                return
            self.apply_record(record)

        def finished(result: int) -> None:
            if (
                result == QDialog.DialogCode.Accepted
                and dialog.selected_record is not None
                and not self.window.closing
            ):
                record = dialog.selected_record
                QTimer.singleShot(0, self.window, lambda: apply_selected(record))

        def saved(record: DiscRecord) -> None:
            # The loaded CD's own entry, edited here, is what the main window
            # shows; otherwise its next change would save over the edit.
            if (
                controller.disc is disc
                and disc.library_id == record.identifier
                and self.library_location() == path_to_library
                and not self.window.closing
            ):
                self.apply_record(record)

        dialog.finished.connect(finished)
        dialog.record_saved.connect(saved)
        dialog.lookup_requested.connect(
            lambda selected: self.batch_metadata(selected, browser=dialog)
        )
        dialog.queue_requested.connect(lambda: self.batch_metadata(browser=dialog))
        self.window.show_dialog(dialog)
