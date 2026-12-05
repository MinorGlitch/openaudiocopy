"""Submit CD Information To Metadata Provider, as Exact Audio Copy offers it.

EAC checks the CD information, asks once and sends it to the selected
provider. GNUDB takes it from OAC directly. MusicBrainz takes disc IDs only on
its website, so OAC opens that page and the user finishes the edit there. The
other providers take nothing, and the command is disabled while one of them is
selected.
"""

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.metadata import MetadataService
from openaudiocopy.core.models.disc import DiscLayout
from openaudiocopy.external.http import TransportError
from openaudiocopy.external.musicbrainz.disc import attach_url
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.metadata.errors import (
    MetadataConfigurationError,
    SubmissionRefused,
    SubmissionRejected,
)
from openaudiocopy.metadata.models import SubmissionReceipt
from openaudiocopy.metadata.providers import ProviderInfo, Submission, provider_info
from openaudiocopy.ui.metadata_controller import configured_metadata_services
from openaudiocopy.ui.metadata_records import record_from_disc
from openaudiocopy.ui.state import PLACEHOLDER_TEXTS
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController

TITLE = "Submit CD Information"


def submission_available(controller: WindowController) -> bool:
    """Whether the command can run: a loaded disc and a provider that takes it."""
    provider = provider_info(str(controller.settings.get("metadata/provider/name")))
    return (
        controller.audio_drive is not None
        and bool(controller.disc.tracks)
        and provider.submission is not Submission.NONE
    )


def confirmed(parent: QWidget, text: str, detail: str) -> bool:
    box = QMessageBox(
        QMessageBox.Icon.Question,
        TITLE,
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        parent,
    )
    box.setInformativeText(detail)
    return box.exec() == QMessageBox.StandardButton.Yes


def _notice(parent: QWidget, icon: QMessageBox.Icon, text: str) -> None:
    box = QMessageBox(icon, TITLE, text, QMessageBox.StandardButton.Ok, parent)
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    box.exec()


def submit_metadata(controller: WindowController) -> None:
    window = controller.window
    if window.closing or controller.workspaces.busy:
        return
    drive = controller.audio_drive
    provider = provider_info(str(controller.settings.get("metadata/provider/name")))
    if drive is None or not controller.disc.tracks:
        _notice(window, QMessageBox.Icon.Information, "Load an audio source first.")
        return

    if provider.submission is Submission.WEBSITE:
        _open_musicbrainz(controller, drive.layout)
    elif provider.submission is Submission.DIRECT:
        _submit_directly(controller, provider, drive.layout)
    else:
        _notice(
            window,
            QMessageBox.Icon.Information,
            f"{provider.name} does not take CD information.",
        )


def _open_musicbrainz(controller: WindowController, layout: DiscLayout) -> None:
    window = controller.window
    try:
        url = attach_url(layout)
    except ValueError as error:
        _notice(window, QMessageBox.Icon.Warning, str(error))
        return

    # A virtual disc's TOC must never reach a public service.
    if controller.virtual_workspace is not None:
        _notice(
            window,
            QMessageBox.Icon.Information,
            "The virtual workspace does not open MusicBrainz. For a real disc, "
            f"OpenAudioCopy opens this page in your browser:\n\n{url}",
        )
        return
    if not confirmed(
        window,
        "Open MusicBrainz to attach this CD's disc ID to a release?",
        "MusicBrainz takes disc IDs on its website. There you choose the "
        "release, sign in and submit the edit.",
    ):
        return
    if not QDesktopServices.openUrl(QUrl(url)):
        _notice(
            window,
            QMessageBox.Icon.Warning,
            f"Your browser could not be opened. Open this page instead:\n\n{url}",
        )


def _submit_directly(
    controller: WindowController, provider: ProviderInfo, layout: DiscLayout
) -> None:
    window = controller.window
    if bool(controller.settings.get("metadata/provider/offline")):
        _notice(
            window,
            QMessageBox.Icon.Information,
            "Work offline is selected. Turn it off in Database Options to submit "
            "CD information.",
        )
        return

    try:
        record = record_from_disc(controller.disc, layout, window.cover.data)
        service = configured_metadata_services(controller)[provider.identifier]
        service.check_submission(record, placeholders=PLACEHOLDER_TEXTS)
    except SubmissionRefused as error:
        _notice(
            window,
            QMessageBox.Icon.Warning,
            f"CD information incompatible with {provider.name}\n\n{error}",
        )
        return
    except (OSError, ValueError) as error:
        _notice(window, QMessageBox.Icon.Warning, str(error))
        return

    if not confirmed(
        window,
        "Are you really sure to submit this CD to the selected metadata "
        f"provider, {provider.name}?",
        f"{provider.name} publishes it at once and checks it later. A record it "
        "rejects is reported by email to your contact address.",
    ):
        return
    dialog = SubmissionDialog(provider, service, layout, record, window)
    window.show_dialog(dialog, media_id=layout.media_id)
    dialog.start()


class SubmissionDialog(TaskDialog):
    """EAC's Transfer window for a submission: a status line and Cancel."""

    def __init__(
        self,
        provider: ProviderInfo,
        service: MetadataService,
        layout: DiscLayout,
        record: DiscRecord,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.provider, self.service = provider, service
        self.disc_layout, self.record = layout, record
        self.receipt: SubmissionReceipt | None = None
        self.setWindowTitle(f"{provider.name} Submission")
        self.setMinimumWidth(380)

        self.status = QLabel("Status : Sending CD information...")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)

        box = QVBoxLayout(self)
        box.addWidget(self.status)
        box.addWidget(self.progress)
        box.addWidget(self.buttons)

        self.buttons.rejected.connect(self.reject)

    def start(self) -> None:
        service, layout, record = self.service, self.disc_layout, self.record
        self.runner.start(
            lambda cancel: service.submit(
                layout, record, cancel, placeholders=PLACEHOLDER_TEXTS
            )
        )

    def reject(self) -> None:
        if self.busy:
            self.status.setText("Status : Canceling...")
            self.buttons.setEnabled(False)
        super().reject()

    def task_finished(self, result: TaskResult) -> None:
        if result.cancelled:
            self.reject()
            return

        self.progress.hide()
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Close")
        name = self.provider.name
        if isinstance(result.value, SubmissionReceipt):
            self.receipt = result.value
            self.status.setText(
                f"Status : Done\n\n{name} answered: {result.value.message}\n"
                f"It checks the record later and reports a rejection by email."
            )
        elif result.error_type is SubmissionRejected:
            self.status.setText(f"{name} refused the CD information: {result.error}")
        elif result.error_type is not None and issubclass(
            result.error_type, (SubmissionRefused, MetadataConfigurationError)
        ):
            self.status.setText(result.error)
        elif result.error_type is not None and issubclass(
            result.error_type, TransportError
        ):
            self.status.setText(f"{name} could not be reached: {result.error}")
        else:
            self.status.setText(f"The CD information was not sent: {result.error}")
