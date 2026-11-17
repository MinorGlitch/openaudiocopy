"""Compose writing services and drive-specific settings for every recording window."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.writing.devices import (
    Recorder,
    RecorderCorrections,
    WriteCompletionAction,
)
from openaudiocopy.devices.hardware.capabilities import HardwareIdentity
from openaudiocopy.devices.writing.completion import WriterTray
from openaudiocopy.devices.writing.native import NativeWriter
from openaudiocopy.devices.writing.offsets import WriterOffsetStore
from openaudiocopy.ui.storage import library_directory

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


@dataclass(frozen=True, slots=True)
class RecordingContext:
    service: WritingService
    offsets: WriterOffsetStore
    identity: Callable[[str, CancellationToken], HardwareIdentity]
    corrections: Callable[[Recorder, CancellationToken], RecorderCorrections]
    readers: Callable[[CancellationToken], tuple[Recorder, ...]]
    load_reader: Callable[[str, CancellationToken], AudioDrive]
    read_correction: Callable[[HardwareIdentity], int | None]


def writer_offsets(controller: WindowController) -> WriterOffsetStore:
    return WriterOffsetStore(
        controller.drive_offsets.directory.parent / "writer-offsets"
    )


def recording_context(controller: WindowController) -> RecordingContext:
    workspace = controller.virtual_workspace
    hardware = workspace.hardware if workspace else controller.hardware
    offsets = writer_offsets(controller)
    read_offsets = controller.drive_offsets

    if workspace is not None:
        backend = workspace.writer
        service = WritingService(
            backend,
            backend.root / "jobs",
            backend.load,
            backend.reserve,
            finish_disc=backend.finish,
        )
    else:
        service = WritingService(
            NativeWriter(),
            library_directory() / "writing",
            hardware.load,
            hardware.reserve,
            hardware.reserve_all,
            finish_disc=WriterTray(hardware).finish,
        )

    def lookup_identity(
        identifier: str, token: CancellationToken
    ) -> HardwareIdentity | None:
        token.check()
        if workspace is not None and identifier == workspace.writer.recorder.identifier:
            return HardwareIdentity(
                device_id=identifier,
                model="Virtual CD recorder",
                firmware="1",
                transport="virtual",
                environment="virtual",
            )
        return hardware.identity(identifier, token)

    def identity(identifier: str, token: CancellationToken) -> HardwareIdentity:
        found = lookup_identity(identifier, token)
        if found is None:
            raise ValueError(
                "The drive did not provide its model and firmware identity"
            )
        return found

    def read_correction(drive: HardwareIdentity) -> int | None:
        if (
            workspace is not None
            and drive.device_id == workspace.writer.recorder.identifier
        ):
            return workspace.writer.read_correction
        saved = read_offsets.load(drive)
        return saved.frames if saved is not None else None

    def corrections(
        recorder: Recorder, token: CancellationToken
    ) -> RecorderCorrections:
        # Missing identity prevents calibration persistence, not ordinary writing.
        drive = lookup_identity(recorder.identifier, token)
        saved = offsets.load(drive)
        read = read_correction(drive) if drive is not None else None
        # Shared profiles, even assigned to a device path, do not establish which
        # recorder and firmware a correction was measured or entered for.
        return RecorderCorrections(
            write=saved.frames if saved is not None else 0,
            read=read if read is not None else 0,
            completion=WriteCompletionAction(
                str(controller.settings.get("drive/writer/eject_mode"))
            ),
        )

    def readers(token: CancellationToken) -> tuple[Recorder, ...]:
        listed = tuple(
            Recorder(item.info.identifier, item.info.name)
            for item in hardware.discover(token)
        )
        if workspace is not None:
            return (workspace.writer.recorder, *listed)
        return listed

    def load_reader(identifier: str, token: CancellationToken) -> AudioDrive:
        if workspace is not None and identifier == workspace.writer.recorder.identifier:
            return workspace.writer.load(identifier, token)
        return hardware.load(identifier, token)

    return RecordingContext(
        service=service,
        offsets=offsets,
        identity=identity,
        corrections=corrections,
        readers=readers,
        load_reader=load_reader,
        read_correction=read_correction,
    )


def show_recorder_features(
    controller: WindowController, *, modal: bool = False
) -> None:
    from PySide6.QtCore import QTimer

    from openaudiocopy.ui.writing.features import RecorderFeaturesWindow

    if controller.window.closing:
        return
    if not modal:
        for existing in controller.window.document_windows:
            if isinstance(existing, RecorderFeaturesWindow):
                existing.raise_()
                existing.activateWindow()
                return

    context = recording_context(controller)
    window = RecorderFeaturesWindow(context.service, controller.window)
    selector = controller.window.drive.selector
    window.recorder_labels = {
        selector.itemData(i): selector.itemText(i)
        for i in range(selector.count())
        if isinstance(selector.itemData(i), str)
    }
    if modal:
        controller.window.show_dialog(window)
    else:
        controller.window.show_document_window(window)
    QTimer.singleShot(0, window.discover)
