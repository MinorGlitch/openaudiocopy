"""Transport presentation and asynchronous handoff to drive operations."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QAbstractSlider

from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.playback.model import PlaybackState, Playlist
from openaudiocopy.playback.disc import DiscSource, track_playlist
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.task_runner import TaskDialog

if TYPE_CHECKING:
    from openaudiocopy.ui.controller import WindowController
    from openaudiocopy.ui.workflows.copy_range import CopyRangeDialog


class PlaybackController(QObject):
    def __init__(self, controller: WindowController) -> None:
        super().__init__(controller)
        self.controller = controller
        self.window = controller.window
        self.service = PlaybackService(self)
        self.apply_preferences()
        self._volume_timer = QTimer(self)
        self._volume_timer.setSingleShot(True)
        self._volume_timer.setInterval(250)
        self._volume_timer.timeout.connect(self.save_volume)
        self.service.volume_changed.connect(self._volume_changed)
        self.service.gain_mode_changed.connect(self._gain_changed)
        self._handoff: Callable[[], None] | None = None
        self._scan = 0
        self._owns_notice = False
        self._scan_position = 0
        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(500)
        self._scan_timer.timeout.connect(self._scan_step)
        self.service.changed.connect(self.refresh)
        self.service.position_changed.connect(self.refresh_position)
        self.service.idle.connect(self._released)
        self.service.error.connect(self._error)
        self.window.position.sliderReleased.connect(self._seek)
        self.window.position.actionTriggered.connect(self._slider_action)
        self.controller.engine.progress.connect(self.refresh)
        self.controller.workspaces.changed.connect(self.refresh)

    def apply_preferences(self) -> None:
        self.service.set_volume(
            (int(self.controller.settings.get("playback/volume")) / 100) ** 2
        )
        self.service.set_device(str(self.controller.settings.get("playback/device")))
        self.service.set_gain_mode(
            str(self.controller.settings.get("playback/replay_gain"))
        )

    def _gain_changed(self, mode: str) -> None:
        try:
            self.controller.settings.update({"playback/replay_gain": mode})
        except (OSError, ValueError) as error:
            self._error(f"Could not save playback mode: {error}")

    def _volume_changed(self, _volume: float) -> None:
        self._volume_timer.start()

    def save_volume(self) -> None:
        self._volume_timer.stop()
        value = round(self.service.volume**0.5 * 100)
        if value == self.controller.settings.get("playback/volume"):
            return
        try:
            self.controller.settings.update({"playback/volume": value})
        except (OSError, ValueError) as error:
            self._error(f"Could not save volume: {error}")

    def disc_removed(self, media_id: str) -> None:
        source = self.service.source
        if isinstance(source, DiscSource) and source.drive.layout.media_id == media_id:
            self._scan_timer.stop()
            self._scan = 0
            self.service.stop()

    def handoff(self, action: Callable[[], None]) -> bool:
        """Return true if the caller must defer until playback releases its source."""

        def after_poll() -> None:
            if not self.handoff(action):
                action()

        if self.controller.media.handoff(after_poll):
            return True
        self._scan_timer.stop()
        self._scan = 0
        if self._handoff is not None and not self.service.busy:
            # The source may have closed before its queued continuation runs.
            # Keep that reservation and replace the pending action atomically.
            self._handoff = action
            self._released()
            return True
        if not self.service.busy:
            if self.service.state == PlaybackState.PAUSED:
                self.service.stop()
            return False
        self._handoff = action
        self.service.stop()
        return True

    def _released(self) -> None:
        action = self._handoff
        if action is None:
            return

        def proceed() -> None:
            if self._handoff is not action:
                return
            self._handoff = None
            if not self.window.closing:
                action()

        QTimer.singleShot(0, proceed)

    def _error(self, text: str) -> None:
        self._scan_timer.stop()
        self._scan = 0
        self.window.profiles.notice.setText(f"Playback: {text}")

    @property
    def controls_available(self) -> bool:
        return (
            not self.window.closing
            and not self.controller.media.busy
            and self._handoff is None
            and not self.controller.engine.reading
            and not (
                isinstance(self.window.active_dialog, TaskDialog)
                and self.window.active_dialog.busy
            )
        )

    def command(self, command: str) -> None:
        if self.controller.media.handoff(lambda: self.command(command)):
            return
        service = self.service
        if not self.controls_available:
            return
        if command == "stop":
            self._scan_timer.stop()
            self._scan = 0
            service.stop()
        elif command == "pause":
            self._scan_timer.stop()
            self._scan = 0
            if service.busy or service.state == PlaybackState.PAUSED:
                service.pause()
        elif command == "play":
            if self.controller.engine.reading:
                return
            self._scan_timer.stop()
            self._scan = 0
            if service.state == PlaybackState.PAUSED:
                service.pause()
            else:
                self.play_selection()
        elif command in ("next", "previous") and service.playlist is not None:
            self._scan_timer.stop()
            self._scan = 0
            playlist = service.playlist
            index, _address = playlist.locate(service.position)
            if command == "next":
                index += 1
            elif service.position - playlist.start(index) < 3 * 44100:
                index -= 1
            if index < 0 or index >= len(playlist.ranges):
                service.stop()
            else:
                service.seek(playlist.start(index))
        elif command in ("forward", "rewind") and service.playlist is not None:
            direction = 1 if command == "forward" else -1
            self._scan = 0 if self._scan == direction else direction
            self._scan_position = service.position
            if self._scan:
                self._scan_timer.start()
            else:
                self._scan_timer.stop()
            self.refresh()

    def play_selection(self) -> None:
        if not self.controls_available:
            return
        drive = self.controller.audio_drive
        if drive is None:
            return
        selected = {i.row() for i in self.window.table.selectionModel().selectedRows()}
        tracks = self.window.model.tracks
        numbers = [t.number for i, t in enumerate(tracks) if i in selected]
        if not numbers:
            numbers = [t.number for t in tracks]
        geometry = {
            t.number: t for t in drive.layout.tracks if t.kind == TrackKind.AUDIO
        }
        numbers = [number for number in numbers if number in geometry]
        if not numbers:
            return
        try:
            playlist = track_playlist(drive, tuple(numbers))
        except ValueError as error:
            self._error(str(error))
            return
        self.service.play(DiscSource(drive), playlist)

    def _scan_step(self) -> None:
        playlist = self.service.playlist
        if (
            not self.controls_available
            or playlist is None
            or self.service.state == PlaybackState.FAILED
        ):
            self._scan_timer.stop()
            self._scan = 0
            return
        self._scan_position += self._scan * 5 * 44100
        if not 0 <= self._scan_position < playlist.frames:
            self.command("stop")
            return
        self.service.seek(self._scan_position)

    def _slider_action(self, action: int) -> None:
        if action == QAbstractSlider.SliderAction.SliderMove.value:
            return
        position = self.window.position.sliderPosition()
        QTimer.singleShot(0, lambda: self._seek_to(position))

    def _seek(self) -> None:
        self._seek_to(self.window.position.value())

    def _seek_to(self, sectors: int) -> None:
        active = self.service.busy or self.service.state == PlaybackState.PAUSED
        if self.controls_available and active and self.service.playlist is not None:
            self._scan_timer.stop()
            self._scan = 0
            self.service.seek(sectors * 588)

    def refresh(self, *_args: object) -> None:
        service = self.service
        available = self.controller.audio_drive is not None and self.controls_available
        buttons = self.window.drive.buttons
        active = service.busy or service.state == PlaybackState.PAUSED
        buttons["play"].setEnabled(available)
        for name in ("pause", "stop", "previous", "next", "rewind", "forward"):
            buttons[name].setEnabled(active and self.controls_available)
        buttons["pause"].setChecked(service.state == PlaybackState.PAUSED)
        buttons["rewind"].setChecked(self._scan == -1)
        buttons["forward"].setChecked(self._scan == 1)
        self.window.position.setEnabled(active and self.controls_available)
        self.refresh_position()
        self.controller.media.refresh_controls()

    def refresh_position(self) -> None:
        service = self.service
        active = service.busy or service.state == PlaybackState.PAUSED
        if service.playlist is not None and active:
            if not self.window.position.isSliderDown():
                self.window.position.setRange(0, (service.playlist.frames + 587) // 588)
                self.window.position.setValue(service.position // 588)
            index, _ = service.playlist.locate(service.position)
            seconds = service.position // 44100
            total = service.playlist.frames // 44100
            text = (
                f"{service.state.value} · {service.playlist.labels[index]} · "
                f"{seconds // 60}:{seconds % 60:02d} / "
                f"{total // 60}:{total % 60:02d}"
            )
            if self.window.position.toolTip() != text:
                self.window.position.setToolTip(text)
            if self.window.profiles.notice.text() != text:
                self.window.profiles.notice.setText(text)
            self._owns_notice = True
        elif not active:
            self.window.position.setValue(0)
            if self._owns_notice:
                self.window.profiles.notice.setText("Playback stopped")
                self._owns_notice = False

    def bind_range(
        self,
        dialog: CopyRangeDialog,
        *,
        correction: SampleFrameOffset | None = None,
        overread: bool = False,
    ) -> None:
        drive = self.controller.audio_drive
        if drive is None:
            return
        service = self.service

        def play() -> None:
            if not self.controls_available:
                return
            start, end = dialog.selected_range
            if dialog.selection_error:
                return
            playlist = Playlist(
                (
                    SampleRange(
                        SampleFramePosition(start * 588), SampleFramePosition(end * 588)
                    ),
                ),
                ("Selected range",),
            )
            service.play(
                DiscSource(
                    drive,
                    correction=correction or SampleFrameOffset(0),
                    overread=overread,
                ),
                playlist,
            )

        def update() -> None:
            dialog.play_button.setEnabled(
                self.controls_available
                and not service.busy
                and not dialog.selection_error
            )
            dialog.pause_button.setText(
                "Resume" if service.state == PlaybackState.PAUSED else "Pause"
            )
            dialog.stop_button.setEnabled(
                self.controls_available
                and (service.busy or service.state == PlaybackState.PAUSED)
            )
            dialog.pause_button.setEnabled(
                self.controls_available
                and (service.busy or service.state == PlaybackState.PAUSED)
            )
            for button, direction in ((dialog.scan_back, -1), (dialog.scan_forward, 1)):
                button.setEnabled(self.controls_available and service.busy)
                button.setChecked(self._scan == direction)
            update_position()

        def update_position() -> None:
            if service.playlist is not None:
                _, address = service.playlist.locate(service.position)
                dialog.set_play_position(address // 588)

        dialog.play_button.clicked.connect(play)
        dialog.pause_button.clicked.connect(lambda: self.command("pause"))
        dialog.stop_button.clicked.connect(lambda: self.command("stop"))
        for button, command in (
            (dialog.scan_back, "rewind"),
            (dialog.scan_forward, "forward"),
        ):
            button.clicked.connect(
                lambda _checked, command=command: (self.command(command), update())
            )
        service.changed.connect(update)
        service.position_changed.connect(update_position)
        dialog.start_position.changed.connect(update)
        dialog.end_position.changed.connect(update)

        def close() -> None:
            service.changed.disconnect(update)
            service.position_changed.disconnect(update_position)
            service.stop()

        dialog.finished.connect(close)
        update()
