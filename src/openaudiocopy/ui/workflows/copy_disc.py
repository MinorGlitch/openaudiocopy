"""Connect independent copying/calibration windows to the current workspace."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

from openaudiocopy.application.writing.copying import DiscCopyService
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.planning.plan import ExtractionSettings
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.writing.disc_types import DiscTypeStore
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.ui.writing.copy import CopyDiscWindow
from openaudiocopy.ui.writing.job import RecorderJobWindow

from .recorders import recording_context
from .write_disc import virtual_media_controls

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


def _show(
    controller: WindowController, window: RecorderJobWindow, *, modal: bool = False
) -> None:
    window.beep = bool(controller.settings.get("general/beep"))
    selector = controller.window.drive.selector
    window.recorder_labels = {
        selector.itemData(i): selector.itemText(i)
        for i in range(selector.count())
        if isinstance(selector.itemData(i), str)
    }
    if controller.virtual_workspace is not None:
        virtual_media_controls(window, controller.virtual_workspace.writer)
    if modal:
        controller.window.show_dialog(window)
    else:
        controller.window.show_document_window(window)
    QTimer.singleShot(0, window.discover)


def show_copying(controller: WindowController) -> None:
    if controller.window.closing:
        return
    for existing in controller.window.document_windows:
        if isinstance(existing, CopyDiscWindow):
            existing.raise_()
            existing.activateWindow()
            return
    context = recording_context(controller)
    workspace = controller.virtual_workspace
    copy_service = DiscCopyService(
        context.service,
        context.service.root / "copies",
        accuraterip=controller.accuraterip,
        ctdb=controller.ctdb,
        gaps=controller._gap_store(),
    )

    def source() -> tuple[AudioDrive, ExtractionSettings]:
        if controller.virtual_workspace is not workspace:
            raise ValueError("The workspace changed. Reopen Copy Audio CD.")
        if controller.workspaces.busy:
            raise ValueError("Wait for the current extraction to finish")
        drive = controller.audio_drive
        if drive is None:
            raise ValueError("Load the source CD in the main window")
        settings = controller.reading(drive)
        return drive, ExtractionSettings(
            read_offset_frames=settings.correction,
            read_mode=settings.mode,
            secure=settings.secure,
            offset_description=settings.offset_description,
            overread=settings.overread,
            speed=settings.speed,
            policy=settings.policy,
            use_accuraterip=bool(
                controller.drive_snapshot(drive).get("drive/offset/accuraterip")
            ),
            use_ctdb=bool(controller.settings.get("verification/ctdb")),
            lock_tray=bool(controller.settings.get("extraction/lock_tray")),
        )

    def handoff(action: Callable[[], None]) -> None:
        if not controller.playback.handoff(action):
            action()

    window = CopyDiscWindow(
        copy_service,
        source,
        handoff,
        controller.window,
        mode=FetchMode.ONLINE,
    )
    # The general values until a recorder's disc is checked; that recorder's
    # own CD-Text, UPC/ISRC and overread choices then apply.
    snapshot = controller.settings.snapshot
    window.overread.setChecked(bool(snapshot.get("drive/offset/overread")))
    window.cdtext.setChecked(bool(snapshot.get("drive/writer/write_cd_text")))
    window.codes.setChecked(bool(snapshot.get("drive/writer/write_codes")))
    window.corrections = context.corrections
    for box, key in (
        (window.delete_image, "write/copy_delete_image"),
        (window.ask_before_writing, "write/copy_ask_before_writing"),
    ):
        box.setChecked(bool(snapshot.get(key)))
        box.toggled.connect(
            lambda checked, key=key: controller.settings.update({key: checked})
        )
    # Beside the drive offsets, as for the CD Layout Editor.
    window.disc_types = DiscTypeStore(
        controller.drive_offsets.directory.parent / "cdr-types.json"
    )
    _show(controller, window)


def show_writer_calibration(
    controller: WindowController,
    *,
    saved: Callable[[HardwareIdentity, int], None] | None = None,
) -> None:
    """Open the offset test CD window. With `saved`, it opens over Drive
    Options and reports each writer offset it saves."""
    from openaudiocopy.ui.writing.calibration import CalibrationWindow

    if controller.window.closing:
        return
    for existing in controller.window.document_windows:
        if isinstance(existing, CalibrationWindow):
            existing.raise_()
            existing.activateWindow()
            return
    if controller.playback.handoff(lambda: show_writer_calibration(controller)):
        return
    context = recording_context(controller)
    window = CalibrationWindow(
        service=context.service,
        identity=context.identity,
        offsets=context.offsets,
        readers=context.readers,
        load_reader=context.load_reader,
        read_correction=context.read_correction,
        parent=controller.window,
    )
    window.corrections = context.corrections
    if saved is not None:
        window.offset_saved.connect(saved)
    _show(controller, window, modal=saved is not None)
