"""Compact controls for delay effects and clipboard mixing."""

from PySide6.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.editor.delays import Delay, Echo, Flanger, Phaser, Reverb
from openaudiocopy.core.editor.mixing import Mix

from .effect_controls import parameter_buttons


def choose_delay(name: str, channels: int, parent: QWidget) -> Delay | None:
    if name == "Reverb":
        return choose_reverb(channels, parent)

    dialog = QDialog(parent)
    dialog.setWindowTitle(name)
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    layout.addLayout(form)

    def number(label: str, value: int, maximum: int, suffix: str) -> QSpinBox:
        field = QSpinBox()
        field.setRange(0, maximum)
        field.setValue(value)
        field.setSuffix(suffix)
        form.addRow(label, field)
        return field

    defaults = {"Echo": Echo(), "Phaser": Phaser(), "Flanger": Flanger()}[name]
    delay = number(
        "Delay",
        defaults.delay_frames,
        2205 if name == "Phaser" else 88_200,
        " samples",
    )
    gain = number("Level", defaults.gain_percent, 100, " %")
    period = None
    if name == "Flanger":
        period = number("Modulation period", 441, 88_200, " samples")
        period.setMinimum(1)

    layout.addWidget(parameter_buttons(dialog))
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    if name == "Flanger":
        assert period is not None
        return Flanger(
            delay_frames=delay.value(),
            period_frames=period.value(),
            gain_percent=gain.value(),
            channels=channels,
        )
    factory = Echo if name == "Echo" else Phaser
    return factory(
        delay_frames=delay.value(), gain_percent=gain.value(), channels=channels
    )


def choose_reverb(channels: int, parent: QWidget) -> Reverb | None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("Reverb")
    layout = QVBoxLayout(dialog)
    defaults = Reverb()
    taps = QGridLayout()
    taps.addWidget(QLabel("Delay · samples"), 0, 1)
    taps.addWidget(QLabel("Level"), 0, 2)
    delays, gains = [], []
    for index, (delay, gain) in enumerate(
        zip(defaults.delays_frames, defaults.gains_percent, strict=True), start=1
    ):
        offset, level = QSpinBox(), QSpinBox()
        offset.setRange(0, 8820)
        offset.setValue(delay)
        level.setRange(0, 100)
        level.setSuffix(" %")
        level.setValue(gain)
        taps.addWidget(QLabel(str(index)), index, 0)
        taps.addWidget(offset, index, 1)
        taps.addWidget(level, index, 2)
        delays.append(offset)
        gains.append(level)
    layout.addLayout(taps)
    layout.addWidget(parameter_buttons(dialog))
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return Reverb(
        delays_frames=tuple(field.value() for field in delays),
        gains_percent=tuple(field.value() for field in gains),
        channels=channels,
    )


def choose_mix(channels: int, parent: QWidget) -> Mix | None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("Paste Mix")
    layout = QVBoxLayout(dialog)
    grid = QGridLayout()
    grid.addWidget(QLabel("Start"), 0, 1)
    grid.addWidget(QLabel("End"), 0, 2)
    fields = []
    for row, label in enumerate(("Original", "Clipboard"), start=1):
        grid.addWidget(QLabel(label), row, 0)
        for column in (1, 2):
            field = QDoubleSpinBox()
            field.setRange(0, 1600)
            field.setValue(50)
            field.setSuffix(" %")
            fields.append(field)
            grid.addWidget(field, row, column)
    layout.addLayout(grid)
    layout.addWidget(parameter_buttons(dialog))
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return Mix(
        original_start=fields[0].value() / 100,
        original_end=fields[1].value() / 100,
        clipboard_start=fields[2].value() / 100,
        clipboard_end=fields[3].value() / 100,
        channels=channels,
    )
