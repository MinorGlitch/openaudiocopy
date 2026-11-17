import pytest
from PySide6.QtWidgets import QDialog, QDoubleSpinBox, QWidget
from pytestqt.qtbot import QtBot

from openaudiocopy.core.editor.effects import GlitchRepair
from openaudiocopy.ui.editor.parameters import choose_effect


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
