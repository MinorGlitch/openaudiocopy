"""User-facing effect controls, translated once into portable settings."""

import math

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.editor.effects import (
    ChannelMode,
    Channels,
    Effect,
    Fade,
    Gain,
    GlitchRepair,
    Interpolate,
    NoiseProfile,
    NoiseReduction,
    Normalize,
    ReplaceFrequencies,
    Reverse,
    Smooth,
)
from openaudiocopy.core.editor.restoration import (
    MAX_GLITCH_SENSITIVITY,
    MIN_GLITCH_SENSITIVITY,
)

from .effect_controls import (
    DCOffsetDialog,
    EqualizerDialog,
    VerticalValue,
    parameter_buttons,
)
from .extended_parameters import choose_delay


def choose_effect(
    name: str,
    channels: int,
    profile: NoiseProfile | None,
    parent: QWidget,
) -> Effect | None:
    direct: dict[str, Effect] = {
        "Reverse": Reverse(channels),
        "Interpolate": Interpolate(channels),
        "Smooth": Smooth(channels=channels),
        "Replace Frequencies": ReplaceFrequencies(channels=channels),
    }
    if name in direct:
        return direct[name]
    if name in ("Echo", "Phaser", "Flanger", "Reverb"):
        return choose_delay(name, channels, parent)
    if name == "Equalizer":
        equalizer = EqualizerDialog(channels, parent)
        return (
            equalizer.effect()
            if equalizer.exec() == QDialog.DialogCode.Accepted
            else None
        )
    if name == "Remove DC offset":
        correction = DCOffsetDialog(channels, parent)
        return (
            correction.effect()
            if correction.exec() == QDialog.DialogCode.Accepted
            else None
        )
    dialog = QDialog(parent)
    dialog.setWindowTitle(name)
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    layout.addLayout(form)
    fields: list[QDoubleSpinBox] = []

    def number(
        label: str, value: float, low: float, high: float, suffix: str = " dB"
    ) -> None:
        field = QDoubleSpinBox()
        field.setRange(low, high)
        field.setDecimals(2)
        field.setValue(value)
        field.setSuffix(suffix)
        fields.append(field)
        form.addRow(label, field)

    log = QCheckBox("Logarithmic fade")
    mode = QComboBox()
    if name == "Gain":
        number("Adjustment", 0, -120, 48)
    elif name == "Normalize":
        dialog.setWindowTitle("Normalize Level")
        number("Normalize to", 100, 0.0001, 100, " %")
        fields[0].setDecimals(4)
        fields[0].setMinimum(0.0001)
    elif name == "Fade":
        number("Start", 0, 0, 1600, " %")
        number("End", 100, 0, 1600, " %")
        form.addRow(log)
    elif name == "Noise reduction":
        if profile is None:
            raise ValueError(
                "Select a noise-only passage and capture its noise profile first"
            )
        attenuation = VerticalValue(
            "Attenuation",
            12,
            0,
            24,
            ticks=("24 dB", "18 dB", "12 dB", "6 dB", "0 dB"),
        )
        layout.insertWidget(0, attenuation)
        fields.append(attenuation.value)
        number("Preserve signals above", -64, -120, 0, " dBFS")
    elif name == "Repair glitches":
        dialog.setWindowTitle("Glitch Removal")
        sensitivity = VerticalValue(
            "Sensitivity of glitch detection",
            GlitchRepair().sensitivity,
            MIN_GLITCH_SENSITIVITY,
            MAX_GLITCH_SENSITIVITY,
            suffix="",
            decimals=0,
            logarithmic=True,
            top="High",
            bottom="Low",
        )
        fields.append(sensitivity.value)
        centered = QHBoxLayout()
        centered.addStretch()
        centered.addWidget(sensitivity)
        centered.addStretch()
        layout.insertLayout(0, centered)
    elif name == "Channel operations":
        for label, value in (
            ("Swap left and right", ChannelMode.SWAP),
            ("Mix to mono", ChannelMode.MONO),
            ("Copy left to right", ChannelMode.LEFT_TO_RIGHT),
            ("Copy right to left", ChannelMode.RIGHT_TO_LEFT),
            ("Invert polarity", ChannelMode.INVERT),
        ):
            mode.addItem(label, value)
        form.addRow("Operation", mode)
    else:
        raise ValueError("Unknown editor operation")

    buttons = parameter_buttons(dialog)
    layout.addWidget(buttons)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    values = [field.value() for field in fields]
    match name:
        case "Gain":
            return Gain(values[0], channels)
        case "Normalize":
            return Normalize(20 * math.log10(values[0] / 100), channels)
        case "Fade":
            return Fade(values[0] / 100, values[1] / 100, log.isChecked(), channels)
        case "Noise reduction":
            assert profile is not None
            return NoiseReduction(profile, values[0], values[1], channels)
        case "Repair glitches":
            return GlitchRepair(int(values[0]), channels)
        case "Channel operations":
            return Channels(ChannelMode(mode.currentData()), channels)
    return None
