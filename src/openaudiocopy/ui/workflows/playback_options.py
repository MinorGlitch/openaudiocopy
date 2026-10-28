"""Shared output-device and listening-volume preferences."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtMultimedia import QMediaDevices
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QSlider,
    QWidget,
)

from openaudiocopy.playback.service import PlaybackService
from openaudiocopy.preferences import Preferences


class PlaybackOptionsDialog(QDialog):
    def __init__(
        self, service: PlaybackService, settings: Preferences, parent: QWidget
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Playback Options")
        self.service, self.settings = service, settings
        self.outputs = QComboBox()
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(round(service.volume**0.5 * 100))
        self.volume.setAccessibleName("Playback volume")
        self.media = QMediaDevices(self)
        self.media.audioOutputsChanged.connect(self.refresh)
        self.refresh()

        layout = QFormLayout(self)
        layout.addRow("Audio output:", self.outputs)
        layout.addRow("Volume:", self.volume)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addRow(self.message)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self.save_volume)
        self.finished.connect(self.save_volume)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self.outputs.activated.connect(self.select_output)
        self.volume.valueChanged.connect(self.change_volume)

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

    def change_volume(self, value: int) -> None:
        self.service.set_volume((value / 100) ** 2)
        self._save_timer.start()

    def save_volume(self) -> None:
        self._save_timer.stop()
        try:
            self.settings.update({"playback/volume": self.volume.value()})
        except (OSError, ValueError) as error:
            self.message.setText(str(error))
