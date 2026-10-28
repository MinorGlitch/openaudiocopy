"""Consistent provider choices and original provider icons across the UI."""

from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QComboBox

from openaudiocopy.metadata.providers import PROVIDERS
from openaudiocopy.ui.icons import icon


def populate_sources(control: QComboBox, selected: str) -> None:
    control.clear()
    control.setAccessibleName("Metadata provider")
    model = control.model()
    assert isinstance(model, QStandardItemModel)
    for provider in PROVIDERS:
        label = provider.name
        if not provider.available:
            label += " (not available yet)"
        control.addItem(
            icon(f"provider-{provider.identifier}"), label, provider.identifier
        )
        if not provider.available:
            item = model.item(control.count() - 1)
            assert item is not None
            item.setEnabled(False)
    control.setCurrentIndex(control.findData(selected))
