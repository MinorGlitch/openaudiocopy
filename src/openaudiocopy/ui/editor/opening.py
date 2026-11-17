"""Confirm a lossy import conversion before starting its background work."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from openaudiocopy.application.editor.opening import ConversionOffer, convert_document
from openaudiocopy.core.models.units import SampleRange

if TYPE_CHECKING:
    from .window import EditorWindow


def confirm_conversion(
    parent: EditorWindow,
    offer: ConversionOffer,
    respond: Callable[[bool], None],
) -> None:
    box = QMessageBox(parent)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    box.setWindowTitle("Convert for Editing")
    box.setText(f"{offer.source.path.name}\n{offer.source.format.description}")
    box.setInformativeText(
        "Convert a working copy to 44.1 kHz, 16-bit stereo?\n\n"
        "This can reduce audio quality. Mono audio will play in both channels. "
        "The original stays unchanged; saving requires a different filename."
    )
    box.setStandardButtons(QMessageBox.StandardButton.Cancel)
    convert = box.addButton("Convert to CD quality", QMessageBox.ButtonRole.AcceptRole)
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)

    # Keep the decision asynchronous: Quit may destroy the editor and its children.
    # Closing an editor that is only hidden must also dismiss its confirmation.
    parent.finished.connect(box.reject)
    box.finished.connect(lambda _result: respond(box.clickedButton() is convert))
    box.open()


def offer_conversion(dialog: EditorWindow, offer: ConversionOffer) -> None:
    if dialog._closing or dialog._dismissed:
        return

    selected = dialog.initial_selection
    try:
        if selected is not None:
            selected = offer.convert_selection(selected)
    except ValueError as error:
        dialog.clear_initial_request()
        dialog.status.setText(str(error))
        return

    confirm_conversion(
        dialog,
        offer,
        lambda accepted: finish_confirmation(dialog, offer, selected, accepted),
    )


def finish_confirmation(
    dialog: EditorWindow,
    offer: ConversionOffer,
    selected: SampleRange | None,
    accepted: bool,
) -> None:
    if dialog._closing or dialog._dismissed:
        return
    if not accepted:
        dialog.clear_initial_request()
        dialog.status.setText("Conversion cancelled. Original file unchanged.")
        return

    dialog.initial_selection = selected
    dialog._operation = "convert_open"
    dialog.start_operation(
        lambda cancel: convert_document(
            offer,
            cancel,
            dialog.worker_progress.report,
            working_directory=dialog.working_directory,
        )
    )
    dialog.status.setText("Converting to CD quality…")
    dialog.progress.setRange(0, 0)
    dialog.refresh()
