"""Shared output-device and listening-volume preferences."""

from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QWidget,
)

from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.widgets.replay_gain import ReplayGainControl
from openaudiocopy.ui.widgets.volume import VolumeControl


class PlaybackOptionsDialog(QDialog):
    def __init__(
        self, service: PlaybackService, settings: Preferences, parent: QWidget
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Playback Options")
        self.service, self.settings = service, settings
        self.outputs = QComboBox()
        self.volume = VolumeControl()
        self.volume.set_volume(service.volume)
        self.media = QMediaDevices(self)
        self.media.audioOutputsChanged.connect(self.refresh)
        self.refresh()

        layout = QFormLayout(self)
        layout.addRow("Audio output:", self.outputs)
        layout.addRow("Volume:", self.volume)
        self.gain = ReplayGainControl(service)
        layout.addRow("ReplayGain:", self.gain)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addRow(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self.outputs.activated.connect(self.select_output)
        self.volume.changed.connect(service.set_volume)
        service.volume_changed.connect(self.volume.set_volume)
        self.finished.connect(self._disconnect)

    def refresh(self) -> None:
        self.outputs.clear()
        self.outputs.addItem("System default", "")
        for device in QMediaDevices.audioOutputs():
            self.outputs.addItem(device.description(), device.id().data().hex())
        index = self.outputs.findData(self.service.device_id)
        if index < 0:
            self.outputs.addItem("Unavailable output", self.service.device_id)
            index = self.outputs.count() - 1
        self.outputs.setCurrentIndex(index)

    def select_output(self, _index: int) -> None:
        identifier = str(self.outputs.currentData())
        try:
            self.settings.update({"playback/device": identifier})
        except (OSError, ValueError) as error:
            self.message.setText(str(error))
            self.refresh()
            return
        self.service.set_device(identifier)

    def _disconnect(self) -> None:
        self.service.volume_changed.disconnect(self.volume.set_volume)
