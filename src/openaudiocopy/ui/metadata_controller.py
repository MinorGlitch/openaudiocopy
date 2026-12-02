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
from openaudiocopy.metadata.errors import MetadataConfigurationError
from openaudiocopy.ui.metadata_login import GD3Login
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.workflows.metadata import MetadataDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController
    from openaudiocopy.ui.main_window import MainWindow


def saved_gd3_account(controller: WindowController) -> tuple[str, str]:
    """The username and password saved in GD3 Options."""
    return (
        str(controller.settings.get("metadata/gd3/username")),
        str(controller.settings.get("metadata/gd3/password")),
    )


def gd3_account(controller: WindowController) -> GD3Credentials | None:
    """The GD3 account lookups use, or None when the user must sign in."""
    if controller.virtual_workspace is not None:
        return GD3Credentials("virtual", "offline-demo-only")

    saved = saved_gd3_account(controller)
    if (
        controller.gd3_credentials is not None
        and controller.gd3_saved_account_at_sign_in == saved
    ):
        return controller.gd3_credentials

    username, password = saved
    if not username or not password:
        return None
    try:
        return GD3Credentials(username, password)
    except MetadataConfigurationError:
        return None


def remember_gd3_sign_in(
    controller: WindowController, credentials: GD3Credentials | None
) -> None:
    """Use a sign-in for this session in place of the saved account."""
    controller.gd3_credentials = credentials
    controller.gd3_saved_account_at_sign_in = saved_gd3_account(controller)


def configured_metadata_services(
    controller: WindowController,
) -> dict[str, MetadataService]:
    """Compose the same providers for inserted discs and saved-library lookups."""
    virtual = controller.virtual_workspace is not None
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
        gd3_credentials=gd3_account(controller),
    )


def show_metadata(
    window: MainWindow,
    *,
    disc_source: bool = False,
    provider: str | None = None,
    cdt_path: Path | None = None,
    sign_in: bool = False,
    sign_in_notice: str = "",
    sign_in_again_on_rejection: bool = True,
) -> None:
    """Review CD information from a provider, the disc's CD-Text or a CDT file.

    sign_in asks for a GD3 account even when one is saved. Like EAC, a rejected
    account is asked for again once, but not straight after a sign-in.
    """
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
    if (
        source_id == "gd3"
        and controller.virtual_workspace is None
        and (sign_in or gd3_account(controller) is None)
    ):
        login = GD3Login(
            window,
            username=saved_gd3_account(controller)[0],
            notice=sign_in_notice,
        )

        def signed_in() -> None:
            if window.closing or controller.audio_drive is not drive:
                return
            remember_gd3_sign_in(controller, login.credentials)
            show_metadata(
                window,
                provider=provider,
                sign_in_again_on_rejection=False,
            )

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
        sign_in_again_on_rejection=sign_in_again_on_rejection,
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
        remember_gd3_sign_in(controller, None)
        show_metadata(
            window,
            provider=provider,
            sign_in=True,
            sign_in_notice=dialog.account_rejection,
        )

    dialog.account_requested.connect(change_account)
    dialog.accepted.connect(apply)
    dialog.start()
