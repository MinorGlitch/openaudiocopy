"""Range selection, audition, then Save As through the ordinary extraction job."""

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog

from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.layout.requirements import unresolved_audio_layout
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleRange, SectorAddress, sector_position
from openaudiocopy.ui.state import Disc
from openaudiocopy.ui.storage import preference_directory

from .copy_range import CopyRangeDialog
from .existing_outputs import NOT_STARTED, ExtractionNotStarted

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


def show_range(controller: WindowController, *, compressed: bool) -> None:
    window = controller.window
    if window.closing or controller.workspaces.busy:
        return
    if controller.playback.handoff(
        lambda: show_range(controller, compressed=compressed)
    ):
        return
    drive = controller.audio_drive
    if drive is None:
        controller._message("Copy Range", "Load an audio CD or virtual disc first.")
        return
    try:
        if not controller.prepare_secure_read(
            lambda: show_range(controller, compressed=compressed)
        ):
            return
    except (ValueError, OSError) as error:
        controller._message("Cannot select range", str(error))
        return
    if unresolved_audio_layout(drive.layout, include_indices=False):
        controller._detect_gaps(
            on_complete=lambda: show_range(controller, compressed=compressed),
        )
        return

    try:
        reading = controller.reading(drive)
        dialog = CopyRangeDialog(window, disc_layout=drive.layout)
    except ValueError as error:
        controller._message("Cannot select range", str(error))
        return
    disc = controller.disc
    controller.playback.bind_range(
        dialog, correction=reading.correction, overread=reading.overread
    )

    # Finish and release audition before any new modal dialog or drive reader.
    def accepted() -> None:
        assert drive is not None
        start, end = dialog.selected_range
        selected = SampleRange(
            sector_position(SectorAddress(start)), sector_position(SectorAddress(end))
        )
        QTimer.singleShot(
            0,
            lambda: save_range(
                controller, selected, compressed=compressed, drive=drive, disc=disc
            ),
        )

    dialog.accepted.connect(accepted)
    window.show_dialog(dialog, media_id=drive.layout.media_id)


def save_range(
    controller: WindowController,
    selected: SampleRange,
    *,
    compressed: bool,
    drive: AudioDrive,
    disc: Disc,
    name: str = "Range",
) -> None:
    """Publish a selected audio interval after rechecking its insertion and owner."""
    window = controller.window
    if (
        window.closing
        or controller.workspaces.busy
        or controller.audio_drive is not drive
        or controller.disc is not disc
    ):
        return
    if controller.playback.handoff(
        lambda: save_range(
            controller,
            selected,
            compressed=compressed,
            drive=drive,
            disc=disc,
            name=name,
        )
    ):
        return
    presets = tuple(p for p in controller.settings.output_presets if p.enabled)
    if compressed and not presets:
        controller._message(
            "Copy Range", "Enable an output preset in Compression Options."
        )
        return
    extension = presets[0].extension if compressed else ".wav"
    directory = controller._last_output_directory or preference_directory(
        controller.settings, "directories/path"
    )
    filename, _ = QFileDialog.getSaveFileName(
        window,
        "Save Waveform",
        str(directory / f"{name}{extension}"),
        f"Audio (*{extension})",
    )
    if (
        not filename
        or window.closing
        or controller.workspaces.busy
        or controller.audio_drive is not drive
        or controller.disc is not disc
    ):
        return
    path = Path(filename)
    if path.suffix.lower() != extension:
        path = path.with_name(path.name + extension)
    try:
        controller.start_extraction(
            path.parent,
            compressed=compressed,
            output_mode=OutputMode.RANGE,
            selection=selected,
            range_name=path.stem,
        )
    except ExtractionNotStarted:
        window.profiles.notice.setText(NOT_STARTED)
    except (ValueError, OSError) as error:
        controller._message("Cannot copy range", str(error))
    else:
        controller._last_output_directory = path.parent
