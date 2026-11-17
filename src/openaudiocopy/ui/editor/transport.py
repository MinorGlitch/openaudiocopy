"""Editor playback controls, clock and output meters."""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.playback.model import PlaybackState
from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.ui.icons import icon
from openaudiocopy.ui.widgets.level_meter import LevelMeter
from openaudiocopy.ui.widgets.replay_gain import ReplayGainControl
from openaudiocopy.ui.widgets.volume import VolumeControl

from .buttons import TOOL_STYLE, tool_button


class EditorTransport(QFrame):
    toggle_requested = Signal()
    stop_requested = Signal()
    start_requested = Signal()
    end_requested = Signal()
    follow_changed = Signal(bool)

    def __init__(
        self,
        service: PlaybackService,
        selection: QWidget,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self._active = False
        self.start_button = tool_button("previous", "Go to start")
        self.play_button = tool_button("play", "Play · Space")
        self.stop_button = tool_button("stop", "Stop")
        self.end_button = tool_button("next", "Go to end")
        self.follow_button = tool_button("follow", "Follow playback", checkable=True)
        self.clock = QLabel("00:00.000")
        clock_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        clock_font.setPointSizeF(16)
        self.clock.setFont(clock_font)
        self.clock.setFixedHeight(36)
        self.clock.setMinimumWidth(150)
        self.volume = VolumeControl(orientation=Qt.Orientation.Vertical)
        self.volume.set_volume(service.volume)
        self.volume.mute.setStyleSheet(TOOL_STYLE)
        self.meter = LevelMeter()
        self._meter_timer = QTimer(self)
        self._meter_timer.setInterval(33)
        self._meter_timer.timeout.connect(self._update_levels)

        transport = QHBoxLayout()
        transport.setContentsMargins(0, 0, 0, 0)
        transport.setSpacing(4)
        for button in (
            self.start_button,
            self.play_button,
            self.stop_button,
            self.end_button,
            self.follow_button,
        ):
            button.setFixedSize(40, 40)
            transport.addWidget(button)
        transport.addStretch()

        playback = QWidget()
        playback.setFixedWidth(220)
        controls = QVBoxLayout(playback)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(12)
        position = ReplayGainControl(service)
        position.setFixedHeight(20)
        controls.addWidget(position)
        controls.addWidget(self.clock)
        controls.addLayout(transport)

        output = QWidget()
        levels = QHBoxLayout(output)
        levels.setContentsMargins(0, 0, 0, 0)
        levels.setSpacing(8)
        levels.addWidget(self.volume)
        levels.addWidget(self.meter)

        layout = QGridLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setHorizontalSpacing(16)
        layout.setVerticalSpacing(6)
        layout.addWidget(playback, 0, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(selection, 0, 2, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(output, 0, 4, Qt.AlignmentFlag.AlignVCenter)
        layout.setColumnStretch(2, 1)
        for column in (1, 3):
            separator = QFrame()
            separator.setFrameShape(QFrame.Shape.VLine)
            separator.setFrameShadow(QFrame.Shadow.Plain)
            layout.addWidget(separator, 0, column)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setSizePolicy(
            self.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Fixed
        )

        self.play_button.clicked.connect(self.toggle_requested)
        self.stop_button.clicked.connect(self.stop_requested)
        self.start_button.clicked.connect(self.start_requested)
        self.end_button.clicked.connect(self.end_requested)
        self.follow_button.toggled.connect(self.follow_changed)
        self.volume.changed.connect(service.set_volume)
        service.volume_changed.connect(self.volume.set_volume)

    def set_position(self, frames: int) -> None:
        milliseconds = frames * 1000 // 44100
        minutes, remainder = divmod(milliseconds, 60_000)
        seconds, fraction = divmod(remainder, 1000)
        self.clock.setText(f"{minutes:02}:{seconds:02}.{fraction:03}")

    def set_state(self, *, ready: bool, owned: bool) -> None:
        playing = owned and self.service.state in (
            PlaybackState.PLAYING,
            PlaybackState.BUFFERING,
        )
        paused = owned and self.service.state == PlaybackState.PAUSED
        self._active = playing
        stopping = owned and self.service.state == PlaybackState.STOPPING
        self.play_button.setEnabled(not stopping and (ready or playing or paused))
        self.stop_button.setEnabled(owned)
        self.start_button.setEnabled(ready or owned)
        self.end_button.setEnabled(ready or owned)
        self.play_button.setIcon(icon("pause" if playing else "play"))
        if playing:
            label = "Pause · Space"
        elif paused:
            label = "Resume · Space"
        else:
            label = "Play · Space"
        self.play_button.setToolTip(label)
        self.play_button.setAccessibleName(label)
        if (playing or not self.meter.settled) and not self._meter_timer.isActive():
            self._meter_timer.start()

    def _update_levels(self) -> None:
        levels = self.service.current_levels() if self._active else (0.0, 0.0)
        self.meter.advance(levels)
        if not self._active and self.meter.settled:
            self._meter_timer.stop()

    def shutdown(self) -> None:
        self._meter_timer.stop()
        self.service.volume_changed.disconnect(self.volume.set_volume)
