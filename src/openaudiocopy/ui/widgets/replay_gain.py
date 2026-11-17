"""A shared playback-mode control; gain never changes the saved audio."""

from PySide6.QtWidgets import QComboBox, QWidget

from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.playback.service import PlaybackService


class ReplayGainControl(QComboBox):
    def __init__(self, service: PlaybackService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName("ReplayGain")
        self.setToolTip("Playback loudness from saved tags, with clipping prevention")
        for mode, label in (
            (GainMode.OFF, "ReplayGain off"),
            (GainMode.TRACK, "Track gain"),
            (GainMode.ALBUM, "Album gain"),
        ):
            self.addItem(label, mode.value)
        self.setCurrentIndex(self.findData(service.gain_mode.value))
        self.currentIndexChanged.connect(
            lambda: service.set_gain_mode(self.currentData())
        )
        service.gain_mode_changed.connect(self._changed)

    def _changed(self, mode: str) -> None:
        self.blockSignals(True)
        self.setCurrentIndex(self.findData(mode))
        self.blockSignals(False)
