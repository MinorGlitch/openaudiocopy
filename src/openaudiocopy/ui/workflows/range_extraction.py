"""Range selection, audition, then Save As through the ordinary extraction job."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog

from openaudiocopy.core.layout.requirements import unresolved_audio_layout
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleRange, SectorAddress, sector_position
from openaudiocopy.ui.reading_settings import reading_settings
from openaudiocopy.ui.storage import preference_directory

from .copy_range import CopyRangeDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


def show_range(controller: WindowController, *, compressed: bool) -> None:
    window = controller.window
    if window.closing or controller.engine.busy:
        return
    if controller.playback.handoff(
        lambda: show_range(controller, compressed=compressed)
    ):
        return
    drive = controller.audio_drive
    if drive is None:
        controller._message("Copy Range", "Load an audio CD or virtual disc first.")
        return
    if unresolved_audio_layout(drive.layout, include_indices=False):
        controller._detect_gaps(
            on_complete=lambda: show_range(controller, compressed=compressed),
        )
        return

    try:
        reading = reading_settings(controller.settings, drive, controller.drive_offsets)
        dialog = CopyRangeDialog(window, disc_layout=drive.layout)
    except ValueError as error:
        controller._message("Cannot select range", str(error))
        return
    disc = controller.disc
    controller.playback.bind_range(dialog, correction=reading.correction)

    def save(selected: SampleRange) -> None:
        if (
            window.closing
            or controller.engine.busy
            or controller.audio_drive is not drive
            or controller.disc is not disc
        ):
            return
        if controller.playback.handoff(lambda: save(selected)):
            return
        presets = tuple(p for p in controller.settings.output_presets if p.enabled)
        if compressed and not presets:
            controller._message(
                "Copy Range", "Enable an output preset in Compression Options."
            )
            return
        extension = presets[0].codec if compressed else "wav"
        directory = controller._last_output_directory or preference_directory(
            controller.settings, "directories/path"
        )
        filename, _ = QFileDialog.getSaveFileName(
            window,
            "Save Waveform",
            str(directory / f"Range.{extension}"),
            f"Audio (*.{extension})",
        )
        if (
            not filename
            or window.closing
            or controller.engine.busy
            or controller.audio_drive is not drive
            or controller.disc is not disc
        ):
            return
        path = Path(filename)
        if path.suffix.lower() != f".{extension}":
            path = path.with_name(path.name + f".{extension}")
        try:
            controller.start_extraction(
                path.parent,
                compressed=compressed,
                output_mode=OutputMode.RANGE,
                selection=selected,
                range_name=path.stem,
            )
        except (ValueError, OSError) as error:
            controller._message("Cannot copy range", str(error))
        else:
            controller._last_output_directory = path.parent

    # Finish and release audition before any new modal dialog or drive reader.
    def accepted() -> None:
        start, end = dialog.selected_range
        selected = SampleRange(
            sector_position(SectorAddress(start)), sector_position(SectorAddress(end))
        )
        QTimer.singleShot(0, lambda: save(selected))

    dialog.accepted.connect(accepted)
    window.show_dialog(dialog)
