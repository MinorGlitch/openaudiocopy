"""First-track inspection, audition and range extraction in one workflow."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QPushButton

from openaudiocopy.application.hidden_audio import (
    HiddenAudioAnalysis,
    analyze_hidden_audio,
)
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.ui.reading_settings import reading_settings
from openaudiocopy.ui.task_runner import TaskResult

from .gap_silence import GapSilenceDialog
from .range_extraction import save_range

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController


class HiddenAudioDialog(GapSilenceDialog):
    discovered = Signal(object)

    def __init__(self, controller: WindowController) -> None:
        drive = controller.audio_drive
        assert drive is not None
        settings = reading_settings(
            controller.settings, drive, controller.drive_offsets
        )
        disc = controller.disc
        super().__init__(
            drive,
            settings,
            controller.playback.service,
            lambda: (
                not controller.window.closing
                and not controller.workspaces.busy
                and controller.disc is disc
                and controller.audio_drive is self.drive
            ),
            controller.window,
            first_only=True,
        )
        self.gap_settings = controller._gap_defaults()
        self.gap_store = controller._gap_store()
        self.compressed = False
        self.setWindowTitle("Hidden Audio Before Track 1")
        self.table.setFixedHeight(
            self.table.header().sizeHint().height()
            + self.table.fontMetrics().height()
            + 12
        )
        self.resize(660, 150)
        self.message.setText("Checking the first-track pregap…")
        self.copy_wav = QPushButton("Copy WAV…")
        self.copy_encoded = QPushButton("Copy compressed…")
        self.controls.insertWidget(2, self.copy_wav)
        self.controls.insertWidget(3, self.copy_encoded)
        self.copy_wav.clicked.connect(lambda: self.copy(compressed=False))
        self.copy_encoded.clicked.connect(lambda: self.copy(compressed=True))
        self.runner.completed.connect(self.refresh_copy)
        self.playback.changed.connect(self.refresh_copy)
        self.refresh_copy()

    def operation(self) -> Callable[[CancellationToken], object]:
        drive, reading = self.drive, self.settings
        settings, store, progress = self.gap_settings, self.gap_store, self.phase.emit
        return lambda cancel: analyze_hidden_audio(
            drive,
            cancel,
            settings=settings,
            store=store,
            correction=reading.correction,
            overread=reading.overread,
            secure=reading.secure if reading.mode == ReadMode.SECURE else None,
            progress=progress,
        )

    def task_finished(self, result: TaskResult) -> None:
        if result.error or result.cancelled or not self.is_current():
            super().task_finished(result)
            return
        value = result.value
        if not isinstance(value, HiddenAudioAnalysis):
            raise TypeError("Invalid hidden-audio result")

        self.drive = value.drive
        self.discovered.emit(value.drive)
        super().task_finished(TaskResult(value.analysis))
        gap = value.analysis.gaps[0]
        if gap.extent is not None:
            self.message.setText(
                f"Range: {gap.extent.start / 44100:.3f} "
                f"to {gap.extent.end / 44100:.3f} s."
            )
        if value.discovery.reason:
            self.message.setText(
                self.message.text() + " Earlier positions could not be confirmed."
            )
            self.message.setToolTip(value.discovery.reason)
        elif value.discovery.reached_limit:
            self.message.setToolTip("Checked to the supported -2 second limit.")

    def refresh_copy(self, *_args: object) -> None:
        selected = self._selection()
        enabled = bool(
            selected is not None
            and selected.extent is not None
            and selected.extent.frames
            and not self.busy
            and self._closing_result is None
            and self.is_current()
        )
        self.copy_wav.setEnabled(enabled)
        self.copy_encoded.setEnabled(enabled)

    def copy(self, *, compressed: bool) -> None:
        self.refresh_copy()
        if not self.copy_wav.isEnabled():
            return
        self.compressed = compressed
        self.accept()

    def done(self, result: int) -> None:
        if not self._disconnected and not self.playback.busy:
            self.playback.changed.disconnect(self.refresh_copy)
        super().done(result)


def show_hidden_audio(controller: WindowController) -> None:
    window = controller.window
    if window.closing or controller.workspaces.busy:
        return
    if controller.playback.handoff(lambda: show_hidden_audio(controller)):
        return
    drive = controller.audio_drive
    if drive is None or drive.layout.tracks[0].kind != TrackKind.AUDIO:
        controller._message("Hidden Audio", "Load a disc with an audio track first.")
        return
    try:
        dialog = HiddenAudioDialog(controller)
    except (ValueError, OSError) as error:
        controller._message("Hidden Audio", str(error))
        return
    disc = controller.disc

    def discovered(updated: object) -> None:
        # The dialog checks the original insertion before publishing its result.
        controller.audio_drive = dialog.drive
        controller._refresh_gaps(dialog.drive.layout)

    def accepted() -> None:
        gap = dialog._selection()
        if gap is None or gap.extent is None:
            return
        QTimer.singleShot(
            0,
            lambda: save_range(
                controller,
                gap.extent,
                compressed=dialog.compressed,
                drive=dialog.drive,
                disc=disc,
                name="Hidden Audio",
            ),
        )

    dialog.discovered.connect(discovered)
    dialog.analyzed.connect(
        lambda analysis: controller.hidden_audio.remember(disc, analysis)
    )
    dialog.accepted.connect(accepted)
    dialog.runner.completed.connect(controller.playback.refresh)
    window.show_dialog(dialog, media_id=drive.layout.media_id)
    QTimer.singleShot(0, dialog.start)
