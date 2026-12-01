import math

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDoubleSpinBox, QSlider, QWidget
from pytestqt.qtbot import QtBot
from support.editor import MemoryAudio, apply, frames, region

from openaudiocopy.core.editor.effects import (
    DC,
    Equalizer,
    GlitchRepair,
    Normalize,
    Pop,
)
from openaudiocopy.ui.editor.effect_controls import (
    DCOffsetDialog,
    EqualizerDialog,
    PopSettingsDialog,
    choose_pop_settings,
)
from openaudiocopy.ui.editor.parameters import choose_effect
from openaudiocopy.ui.editor.results import PopListModel
from openaudiocopy.ui.editor.selection_dialogs import (
    InsertSilenceDialog,
    PopResultsDialog,
    choose_silence,
)


@pytest.mark.parametrize("requested, accepted", ((0, 10), (65535, 10000)))
def test_glitch_controls_offer_only_supported_settings(
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
    requested: int,
    accepted: int,
) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)

    def choose(dialog: QDialog) -> QDialog.DialogCode:
        field = dialog.findChild(QDoubleSpinBox)
        assert field is not None
        assert (field.minimum(), field.maximum(), field.decimals()) == (10, 10000, 0)
        field.setValue(requested)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", choose)
    assert choose_effect("Repair glitches", 3, None, parent) == GlitchRepair(accepted)


@pytest.fixture
def parent(qtbot: QtBot) -> QWidget:
    widget = QWidget()
    qtbot.addWidget(widget)
    return widget


@pytest.mark.parametrize("percent", [0.0001, 50, 100])
def test_percent_normalization_maps_to_peak_level(
    parent: QWidget, monkeypatch: pytest.MonkeyPatch, percent: float
) -> None:
    def choose(dialog: QDialog) -> QDialog.DialogCode:
        assert dialog.windowTitle() == "Normalize Level"
        field = dialog.findChild(QDoubleSpinBox)
        assert field is not None
        assert field.suffix() == " %"
        field.setValue(percent)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", choose)
    effect = choose_effect("Normalize", 1, None, parent)
    assert isinstance(effect, Normalize)
    assert effect.target_dbfs == pytest.approx(20 * math.log10(percent / 100))
    assert effect.channels == 1
    output = frames(apply(MemoryAudio([(1000, -1000)]), effect))
    assert output == [(round(32767 * percent / 100), -1000)]


def test_equalizer_has_band_faders_and_independent_master_reset(
    parent: QWidget, qtbot: QtBot
) -> None:
    dialog = EqualizerDialog(2, parent)
    qtbot.addWidget(dialog)
    controls = (*dialog.bands, dialog.master)
    assert len(controls) == 9
    assert all(
        control.slider.orientation() == Qt.Orientation.Vertical for control in controls
    )

    values = (-24, -12, -6, -3, 3, 6, 12, 24)
    for control, value in zip(dialog.bands, values, strict=True):
        control.value.setValue(value)
    dialog.master.value.setValue(-1.25)
    assert dialog.effect() == Equalizer(values, -1.25, channels=2)

    dialog.reset_button.click()
    assert dialog.effect() == Equalizer(channels=2)
    assert all(control.slider.value() == 0 for control in controls)


@pytest.mark.parametrize(
    "position, threshold", [(10, 10), (20, 100), (30, 1000), (40, 10000)]
)
def test_glitch_fader_uses_recovered_logarithmic_threshold(
    parent: QWidget,
    monkeypatch: pytest.MonkeyPatch,
    position: int,
    threshold: int,
) -> None:
    def choose(dialog: QDialog) -> QDialog.DialogCode:
        slider = dialog.findChild(QSlider)
        assert slider is not None and slider.invertedAppearance()
        assert (slider.minimum(), slider.maximum()) == (10, 40)
        slider.setValue(11)
        slider.setValue(position)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", choose)
    from openaudiocopy.core.editor.effects import GlitchRepair

    assert choose_effect("Repair glitches", 3, None, parent) == GlitchRepair(threshold)


def test_dc_manual_corrections_and_automatic_mean_use_selected_channel(
    parent: QWidget, qtbot: QtBot
) -> None:
    dialog = DCOffsetDialog(1, parent)
    qtbot.addWidget(dialog)
    source = MemoryAudio([(100, -300), (200, -400)])
    assert dialog.effect() == DC(channels=1)
    assert frames(apply(source, dialog.effect())) == [(-50, -300), (50, -400)]

    dialog.automatic.setChecked(False)
    assert dialog.left.isEnabled() and not dialog.right.isEnabled()
    dialog.left.setValue(-75)
    dialog.right.setValue(300)
    assert frames(apply(source, dialog.effect())) == [(25, -300), (125, -400)]


def test_silence_dialog_returns_exact_sample_count(
    parent: QWidget, monkeypatch: pytest.MonkeyPatch
) -> None:
    def choose(dialog: QDialog) -> QDialog.DialogCode:
        assert isinstance(dialog, InsertSilenceDialog)
        dialog.samples.setValue(44101)
        assert dialog.duration.text() == "00:00:01.000023"
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", choose)
    assert choose_silence(parent) == 44101


def test_pop_dialog_exposes_supported_sensitivity_and_length(
    parent: QWidget, monkeypatch: pytest.MonkeyPatch
) -> None:
    def choose(dialog: QDialog) -> QDialog.DialogCode:
        assert isinstance(dialog, PopSettingsDialog)
        assert (dialog.length.value.minimum(), dialog.length.value.maximum()) == (
            8,
            1024,
        )
        dialog.sensitivity.value.setValue(8.25)
        dialog.length.value.setValue(128)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", choose)
    assert choose_pop_settings(parent) == (8.25, 128)


def test_parameter_cancellation_returns_no_operation(
    parent: QWidget, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(QDialog, "exec", lambda _dialog: QDialog.DialogCode.Rejected)
    for name in ("Normalize", "Equalizer", "Remove DC offset", "Repair glitches"):
        assert choose_effect(name, 3, None, parent) is None
    assert choose_pop_settings(parent) is None
    assert choose_silence(parent) is None


def test_pop_results_keep_channels_separate_without_selecting_on_refresh(
    parent: QWidget, qtbot: QtBot
) -> None:
    source = PopListModel(parent)
    source.set_results(
        (Pop(region(20, 24), 1), Pop(region(100, 110), 0), Pop(region(200, 210), 1))
    )
    selections: list[int] = []
    dialog = PopResultsDialog(source, selections.append, parent)
    qtbot.addWidget(dialog)
    dialog.show()
    assert not dialog.isModal()
    assert dialog.model.rowCount() == 2
    assert selections == []
    left = dialog.model.index(0, 0)
    right = dialog.model.index(1, 1)
    assert dialog.model.source_index(left) == 1
    assert dialog.model.source_index(right) == 2
    assert dialog.model.data(left) == "00:00:00.002268"
    assert dialog.model.source_index(dialog.model.index(1, 0)) is None

    qtbot.mouseClick(
        dialog.table.viewport(),
        Qt.MouseButton.LeftButton,
        pos=dialog.table.visualRect(right).center(),
    )
    assert selections == [2]
    source.set_results(())
    assert dialog.model.rowCount() == 0
    assert dialog.count.text() == "0 possible pops"
    assert selections == [2]
