"""Bind one metadata review to the loaded disc and its current edits."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QMessageBox

from openaudiocopy.application.cdtext_files import CdtMetadataProvider
from openaudiocopy.application.disc_metadata_provider import DiscMetadataProvider
from openaudiocopy.application.metadata import (
    MetadataService,
    ProviderSettings,
    metadata_services,
)
from openaudiocopy.application.metadata_artwork import metadata_artwork
from openaudiocopy.demo.workspace import DEMO_CONTACT
from openaudiocopy.external.gd3.soap import GD3Credentials
from openaudiocopy.ui.metadata_login import GD3Login
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.workflows.metadata import MetadataDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController
    from openaudiocopy.ui.main_window import MainWindow


def configured_metadata_services(
    controller: WindowController,
) -> dict[str, MetadataService]:
    """Compose the same providers for inserted discs and saved-library lookups."""
    virtual = controller.virtual_workspace is not None
    credentials = controller.gd3_credentials
    if virtual:
        credentials = GD3Credentials("virtual", "offline-demo-only")
    settings = controller.settings
    return metadata_services(
        controller.persistence.library_location(),
        controller.resources,
        ProviderSettings(
            musicbrainz_contact=DEMO_CONTACT
            if virtual
            else str(settings.get("metadata/musicbrainz/contact")),
            gnudb_email="virtual@workspace.invalid"
            if virtual
            else str(settings.get("metadata/gnudb/email")),
            ctdb_search=str(settings.get("metadata/ctdb/search")),
            gd3_eac_subscription=bool(settings.get("metadata/gd3/eac_subscription")),
        ),
        gd3_credentials=credentials,
    )


def show_metadata(
    window: MainWindow,
    *,
    disc_source: bool = False,
    provider: str | None = None,
    cdt_path: Path | None = None,
) -> None:
    controller = window.controller
    if window.closing or controller.workspaces.busy:
        return
    controller.insertion.dismiss()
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
    source_id = (
        "cdtext"
        if disc_source or cdt_path is not None
        else provider or str(controller.settings.get("metadata/provider/name"))
    )
    credentials = controller.gd3_credentials
    if controller.virtual_workspace:
        credentials = GD3Credentials("virtual", "offline-demo-only")
    elif source_id == "gd3" and credentials is None:
        login = GD3Login(window)

        def signed_in() -> None:
            if window.closing or controller.audio_drive is not drive:
                return
            controller.gd3_credentials = login.credentials
            show_metadata(window, provider=provider)

        window.show_dialog(login, media_id=drive.layout.media_id)
        login.accepted.connect(signed_in)
        return
    try:
        current = record_from_disc(disc, drive.layout, window.cover.data)
        if disc_source or cdt_path is not None:
            services = {
                "cdtext": MetadataService(
                    controller.persistence.library_location(),
                    CdtMetadataProvider(cdt_path)
                    if cdt_path is not None
                    else DiscMetadataProvider(drive),
                )
            }
        else:
            services = configured_metadata_services(controller)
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
            or controller.media.check_failed
            or controller.audio_drive is not drive
            or controller.disc is not disc
            or controller.workspaces.busy
        ):
            return False
        try:
            latest = record_from_disc(disc, drive.layout, window.cover.data)
        except ValueError:
            return False
        return latest.content_hash == current.content_hash

    dialog = MetadataDialog(
        drive.layout,
        current,
        services.get(source_id),
        metadata_artwork(controller.resources),
        window,
        source_id=source_id,
        can_apply=can_apply,
        offline=bool(controller.settings.get("metadata/provider/offline")),
    )
    if cdt_path is not None:
        dialog.setWindowTitle(f"Import CD-Text · {cdt_path.name}")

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

    window.show_dialog(dialog, media_id=drive.layout.media_id)

    def change_account() -> None:
        if dialog.busy or window.closing:
            return
        dialog.reject()
        controller.gd3_credentials = None
        show_metadata(window, provider=provider)

    dialog.account_requested.connect(change_account)
    dialog.accepted.connect(apply)
    dialog.start()
