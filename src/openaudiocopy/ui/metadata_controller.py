"""Bind one metadata review to the loaded disc and its current edits."""

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QMessageBox

from openaudiocopy.application.disc_metadata_provider import DiscMetadataProvider
from openaudiocopy.application.metadata import MetadataService, metadata_services
from openaudiocopy.demo.workspace import DEMO_CONTACT
from openaudiocopy.external.cover_art import CoverArtProvider
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.workflows.metadata import MetadataDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.main_window import MainWindow


def show_metadata(window: MainWindow, *, disc_source: bool = False) -> None:
    controller = window.controller
    if window.closing or controller.engine.busy:
        return
    if disc_source and controller.playback.handoff(
        lambda: show_metadata(window, disc_source=True)
    ):
        return
    drive, disc = controller.audio_drive, controller.disc
    if drive is None:
        window.show_dialog(
            QMessageBox(
                QMessageBox.Icon.Information,
                "Get CD Information",
                "Load an audio source first.",
                QMessageBox.StandardButton.Ok,
                window,
            )
        )
        return
    try:
        current = record_from_disc(disc, drive.layout, window.cover.data)
        if disc_source:
            services = {
                "cdtext": MetadataService(
                    controller.persistence.library_location(),
                    DiscMetadataProvider(drive),
                )
            }
        else:
            services = metadata_services(
                controller.persistence.library_location(),
                controller.resources,
                DEMO_CONTACT
                if controller.virtual_workspace
                else str(controller.settings.get("metadata/musicbrainz/contact")),
            )
    except (OSError, ValueError) as error:
        window.show_dialog(
            QMessageBox(
                QMessageBox.Icon.Warning,
                "Get CD Information",
                str(error),
                QMessageBox.StandardButton.Ok,
                window,
            )
        )
        return

    def can_apply() -> bool:
        if (
            window.closing
            or controller.audio_drive is not drive
            or controller.disc is not disc
            or controller.engine.busy
        ):
            return False
        try:
            latest = record_from_disc(disc, drive.layout, window.cover.data)
        except ValueError:
            return False
        return latest.content_hash == current.content_hash

    source_id = (
        "cdtext"
        if disc_source
        else str(controller.settings.get("metadata/provider/name"))
    )
    dialog = MetadataDialog(
        drive.layout,
        current,
        services.get(source_id),
        CoverArtProvider(controller.resources),
        window,
        source_id=source_id,
        can_apply=can_apply,
        offline=bool(controller.settings.get("metadata/musicbrainz/offline")),
    )

    def apply() -> None:
        if dialog.accepted_record is None or window.closing:
            return
        if not can_apply():
            window.profiles.notice.setText(
                "Metadata not applied: your edits changed during review."
            )
            return
        controller._apply_library_record(dialog.accepted_record)
        window.profiles.notice.setText("Accepted metadata applied.")

    window.show_dialog(dialog)
    dialog.accepted.connect(apply)
    dialog.start()
