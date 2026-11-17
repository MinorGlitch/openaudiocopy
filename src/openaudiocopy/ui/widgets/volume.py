"""Listening level, expressed as attenuation from the file's original level."""

import math

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.ui.icons import icon


class VolumeControl(QWidget):
    changed = Signal(float)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        orientation: Qt.Orientation = Qt.Orientation.Horizontal,
    ) -> None:
        super().__init__(parent)
        self._volume = 1.0
        self._unmuted = 1.0
        self.mute = QToolButton()
        self.mute.setAutoRaise(True)
        self.mute.setCheckable(True)
        self.mute.setFixedSize(30, 30)
        self.slider = QSlider(orientation)
        self.slider.setRange(-801, 0)
        self.slider.setSingleStep(10)
        self.slider.setPageStep(30)
        self.slider.setAccessibleName("Playback volume in decibels")
        self.slider.setToolTip("Playback volume · 0 dB is the original level")
        self.readout = QLabel()
        self.readout.setFixedWidth(65)

        if orientation == Qt.Orientation.Vertical:
            layout = QVBoxLayout(self)
            self.setFixedSize(60, 152)
            self.slider.setFixedHeight(92)
            self.readout.setFixedSize(60, 20)
            self.mute.setFixedSize(32, 32)
            self.readout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.mute, 0, Qt.AlignmentFlag.AlignHCenter)
            layout.addWidget(self.slider, 0, Qt.AlignmentFlag.AlignHCenter)
            layout.addWidget(self.readout)
        else:
            layout = QHBoxLayout(self)
            self.slider.setFixedWidth(115)
            self.readout.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            layout.addWidget(self.mute)
            layout.addWidget(self.slider)
            layout.addWidget(self.readout)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4 if orientation == Qt.Orientation.Vertical else 3)

        self.slider.valueChanged.connect(self._adjust)
        self.mute.clicked.connect(self._toggle_mute)
        self.set_volume(1.0)

    def set_volume(self, volume: float) -> None:
        self._volume = max(0.0, min(volume, 1.0))
        if self._volume:
            self._unmuted = self._volume
        decibels = 20 * math.log10(self._volume) if self._volume else -80.1
        self.slider.blockSignals(True)
        self.slider.setValue(round(decibels * 10))
        self.slider.blockSignals(False)
        self.mute.setChecked(not self._volume)
        label = "Unmute" if not self._volume else "Mute"
        self.mute.setAccessibleName(label)
        self.mute.setToolTip(label)
        self.mute.setIcon(icon("volume-muted" if not self._volume else "volume"))
        self.readout.setText(f"{decibels:.1f} dB" if self._volume else "−∞ dB")

    def _adjust(self, value: int) -> None:
        volume = 0.0 if value == -801 else 10 ** (value / 200)
        self.set_volume(volume)
        self.changed.emit(volume)

    def _toggle_mute(self) -> None:
        volume = self._unmuted if not self._volume else 0.0
        self.set_volume(volume)
        self.changed.emit(volume)
