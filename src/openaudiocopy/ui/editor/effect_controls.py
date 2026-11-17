"""Compact controls for the editor's recovered effect parameter layouts."""

import math

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.editor.effects import DC, Equalizer


class VerticalValue(QWidget):
    """A vertical fader with an exact value field and labeled endpoints."""

    def __init__(
        self,
        label: str,
        value: float,
        minimum: float,
        maximum: float,
        *,
        suffix: str = " dB",
        decimals: int = 2,
        logarithmic: bool = False,
        show_scale: bool = True,
        top: str | None = None,
        bottom: str | None = None,
        ticks: tuple[str, ...] | None = None,
    ) -> None:
        super().__init__()
        self.logarithmic = logarithmic
        self.factor = 10**decimals
        self.value = QDoubleSpinBox()
        self.value.setRange(minimum, maximum)
        self.value.setDecimals(decimals)
        self.value.setSuffix(suffix)
        self.value.setValue(value)
        self.value.setAccessibleName(label)
        self.value.setMaximumWidth(100 if show_scale else 80)
        self.slider = QSlider(Qt.Orientation.Vertical)
        self.slider.setAccessibleName(label)
        if logarithmic:
            self.slider.setRange(10, 40)
            self.slider.setInvertedAppearance(True)
        else:
            self.slider.setRange(
                round(minimum * self.factor), round(maximum * self.factor)
            )
        self.slider.setMinimumHeight(155)

        fader = QHBoxLayout()
        fader.addStretch()
        fader.addWidget(self.slider)
        if show_scale:
            scale = QVBoxLayout()
            if ticks is None:
                ticks = (
                    top if top is not None else f"{maximum:g}{suffix}",
                    bottom if bottom is not None else f"{minimum:g}{suffix}",
                )
            for index, tick in enumerate(ticks):
                if index:
                    scale.addStretch()
                scale.addWidget(QLabel(tick))
            fader.addLayout(scale)
        fader.addStretch()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        caption = QLabel(label)
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(caption)
        layout.addWidget(self.value, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addLayout(fader)

        self.value.valueChanged.connect(self._value_changed)
        self.slider.valueChanged.connect(self._slider_changed)
        self._value_changed(value)

    def _value_changed(self, value: float) -> None:
        if self.logarithmic:
            position = int(10 * math.log10(value))
        else:
            position = round(value * self.factor)
        with QSignalBlocker(self.slider):
            self.slider.setValue(position)

    def _slider_changed(self, position: int) -> None:
        if self.logarithmic:
            value = int(10 ** (position / 10))
        else:
            value = position / self.factor
        with QSignalBlocker(self.value):
            self.value.setValue(value)


def parameter_buttons(dialog: QDialog, *, text: str = "Preview") -> QDialogButtonBox:
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText(text)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    return buttons


class EqualizerDialog(QDialog):
    def __init__(self, channels: int, parent: QWidget) -> None:
        super().__init__(parent)
        self.channels = channels
        self.setWindowTitle("Equalize")
        self.bands = tuple(
            VerticalValue(label, 0, -24, 24, decimals=1, show_scale=False)
            for label in (
                "86 Hz",
                "172 Hz",
                "345 Hz",
                "689 Hz",
                "1.4 kHz",
                "2.8 kHz",
                "6.9 kHz",
                "17.2 kHz",
            )
        )
        self.master = VerticalValue(
            "Master", 0, -24, 24, ticks=("+24 dB", "+12 dB", "0 dB", "-12 dB", "-24 dB")
        )
        frequency = QGroupBox("Frequency Gain")
        band_row = QHBoxLayout(frequency)
        for band in self.bands:
            band_row.addWidget(band)
        master = QGroupBox("Master Gain")
        master_layout = QVBoxLayout(master)
        master_layout.addWidget(self.master)
        controls = QHBoxLayout()
        controls.addWidget(frequency)
        controls.addWidget(master)
        self.reset_button = QPushButton("Reset Values")

        buttons = QHBoxLayout()
        buttons.addWidget(self.reset_button)
        buttons.addStretch()
        buttons.addWidget(parameter_buttons(self))
        layout = QVBoxLayout(self)
        layout.addLayout(controls)
        layout.addLayout(buttons)

        self.reset_button.clicked.connect(self.reset_values)

    def reset_values(self) -> None:
        for control in (*self.bands, self.master):
            control.value.setValue(0)

    def effect(self) -> Equalizer:
        return Equalizer(
            bands_db=tuple(band.value.value() for band in self.bands),
            master_db=self.master.value.value(),
            channels=self.channels,
        )


class DCOffsetDialog(QDialog):
    def __init__(self, channels: int, parent: QWidget) -> None:
        super().__init__(parent)
        self.channels = channels
        self.setWindowTitle("Correct DC Offset")
        self.left = QSpinBox()
        self.right = QSpinBox()
        for field in (self.left, self.right):
            field.setRange(-65_535, 65_535)
            field.setSuffix(" sample values")
        self.automatic = QCheckBox("Autodetect")
        self.automatic.setChecked(True)

        form = QFormLayout()
        form.addRow("Left channel", self.left)
        form.addRow("Right channel", self.right)
        form.addRow(self.automatic)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(parameter_buttons(self))

        self.automatic.toggled.connect(self._controls)
        self._controls()

    def _controls(self) -> None:
        self.left.setEnabled(not self.automatic.isChecked() and bool(self.channels & 1))
        self.right.setEnabled(
            not self.automatic.isChecked() and bool(self.channels & 2)
        )

    def effect(self) -> DC:
        if self.automatic.isChecked():
            return DC(channels=self.channels)

        return DC(
            left=self.left.value(),
            right=self.right.value(),
            channels=self.channels,
        )


class PopSettingsDialog(QDialog):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Pop Detection")
        self.sensitivity = VerticalValue(
            "Pop Sensitivity",
            6,
            0,
            24,
            ticks=("24 dB", "18 dB", "12 dB", "6 dB", "0 dB"),
        )
        self.length = VerticalValue(
            "Pop Length",
            512,
            8,
            1024,
            suffix=" samples",
            decimals=0,
            ticks=("Long", "Medium", "Short"),
        )

        row = QHBoxLayout()
        row.addWidget(self.sensitivity)
        row.addWidget(self.length)
        layout = QVBoxLayout(self)
        layout.addLayout(row)
        layout.addWidget(parameter_buttons(self, text="Analyze"))


def choose_pop_settings(parent: QWidget) -> tuple[float, int] | None:
    dialog = PopSettingsDialog(parent)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.sensitivity.value.value(), int(dialog.length.value.value())
