"""Inspect available recorder functions using the normal media query."""

from collections.abc import Callable

from PySide6.QtWidgets import QFormLayout, QLabel, QPushButton, QWidget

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
        self.burn_options.hide()

        form = QFormLayout()
        for name, title in FEATURES:
            label = QLabel("—")
            self.values[name] = label
            form.addRow(title, label)
        self.content.addLayout(form)
        self.content.addStretch()
        self.status.setText("Insert a CD to inspect the available writing features.")

        # EAC's Apply: opened from Drive Options, it ticks the Writer page's
        # CD-Text and UPC/ISRC boxes for that drive's recorder.
        self.apply_button = QPushButton("Apply")
        self.apply_button.setAutoDefault(False)
        self.apply_button.hide()
        self.action_row.insertWidget(self.action_row.count() - 1, self.apply_button)
        self.detected: Callable[[bool | None, bool | None], None] | None = None
        self.apply_button.clicked.connect(self._apply)
        self._controls()

    def offer_apply(
        self, recorder: str, detected: Callable[[bool | None, bool | None], None]
    ) -> None:
        self.preferred_recorder = recorder
        self.detected = detected
        self.apply_button.show()
        self.close_button.setText("OK")
        self._controls()

    def update_actions(self, idle: bool) -> None:
        chosen = self.recorder.currentData()
        self.apply_button.setEnabled(
            idle
            and self.detected is not None
            and self.media is not None
            and getattr(chosen, "identifier", None) == self.preferred_recorder
        )

    def _apply(self) -> None:
        if self.detected is None or self.media is None:
            return
        capabilities = self.media.capabilities
        self.detected(capabilities.cd_text, capabilities.codes)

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
