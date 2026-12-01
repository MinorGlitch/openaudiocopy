"""Inspect available recorder functions using the normal media query."""

from PySide6.QtWidgets import QFormLayout, QLabel, QWidget

from openaudiocopy.application.writing.service import WritingService

from .job import RecorderJobWindow

FEATURES = (
    ("cd_text", "CD-Text"),
    ("codes", "MCN / ISRC"),
    ("indices", "Track indices"),
    ("recorded_pregaps", "Audio in pregaps"),
    ("negative_prefix", "Audio before sector zero"),
    ("simulation", "Test writing"),
)


class RecorderFeaturesWindow(RecorderJobWindow):
    def __init__(self, service: WritingService, parent: QWidget | None = None) -> None:
        super().__init__(service, parent)
        self.setWindowTitle("Recorder Features")
        self.resize(560, 420)
        self.values: dict[str, QLabel] = {}
        self.recorder_settings.hide()
        self.burn_options.hide()

        form = QFormLayout()
        for name, title in FEATURES:
            label = QLabel("—")
            self.values[name] = label
            form.addRow(title, label)
        self.content.addLayout(form)
        self.content.addStretch()
        self.status.setText("Insert a CD to inspect the available writing features.")
        self._controls()

    def inspect(self) -> None:
        if not self.busy and not self._closing:
            for label in self.values.values():
                label.setText("—")
        super().inspect()

    def _inspection(self, value: object) -> None:
        super()._inspection(value)
        assert self.media is not None
        for name, label in self.values.items():
            available = getattr(self.media.capabilities, name)
            if available is None:
                # The recorder gave no answer; that is not a detected feature.
                label.setText("Not determined")
            elif available:
                label.setText("Available")
            else:
                label.setText("Unavailable")
