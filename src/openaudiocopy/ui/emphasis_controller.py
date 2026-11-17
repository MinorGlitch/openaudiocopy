"""Drive handoff and stale-result checks for the emphasis review window."""

from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.virtual import VirtualDrive
from openaudiocopy.ui.workflows.emphasis import EmphasisDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


def show_emphasis(controller: WindowController) -> None:
    if controller.playback.handoff(lambda: show_emphasis(controller)):
        return
    if controller.workspaces.busy or controller.window.closing:
        return
    drive = controller.audio_drive
    if drive is None:
        return
    original = drive.layout
    dialog = EmphasisDialog(drive, controller.window)

    def finished(_result: int) -> None:
        if (
            controller.window.closing
            or controller.workspaces.busy
            or controller.audio_drive is not drive
            or drive.layout != original
            or dialog.applied is None
        ):
            return
        if isinstance(drive, (HardwareDrive, VirtualDrive)):
            controller.audio_drive = drive.with_layout(dialog.applied)
            controller.playback.refresh()

    dialog.finished.connect(finished)
    controller.window.show_dialog(dialog, media_id=drive.layout.media_id)
    QTimer.singleShot(0, dialog.start)
