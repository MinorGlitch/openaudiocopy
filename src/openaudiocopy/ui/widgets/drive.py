"""Drive selector and compact transport toolbar."""

from PySide6.QtCore import QSize, Signal
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.metadata.providers import PROVIDERS, provider_info
from openaudiocopy.ui.availability import mark_unimplemented
from openaudiocopy.ui.icons import icon

from .metadata_button import MetadataButton


class DrivePanel(QWidget):
    command_requested = Signal(str)
    provider_selected = Signal(str)

    def __init__(self) -> None:
        super().__init__()

        self.setFixedWidth(405)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 10, 0)
        layout.setSpacing(14)

        self.selector = QComboBox()
        self.selector.setAccessibleName("CD drive")
        self.selector.addItem("No CD drive connected")
        self.selector.setToolTip(
            "Choose EAC → Load Audio CD… to select an optical drive."
        )
        layout.addWidget(self.selector)

        transport = QHBoxLayout()
        transport.setSpacing(3)
        self.buttons: dict[str, QToolButton] = {}

        for name, tooltip in (
            ("play", "Play selected track"),
            ("pause", "Pause"),
            ("stop", "Stop"),
            ("previous", "Previous track"),
            ("rewind", "Rewind"),
            ("forward", "Fast forward"),
            ("next", "Next track"),
            ("eject", "Eject CD"),
            ("disc", "CD information"),
            ("metadata", "Get CD information from metadata provider"),
        ):
            button = QToolButton()
            button.setObjectName(f"transport_{name}")
            button.setAccessibleName(tooltip)
            button.setToolTip(tooltip)
            button.setIcon(icon(name))
            button.setIconSize(QSize(19, 19))
            button.setFixedSize(31, 30)

            if name == "eject":
                mark_unimplemented(
                    button,
                    "Removes the loaded source only. "
                    "Physical ejection is not implemented.",
                )
            if name in ("pause", "rewind", "forward"):
                button.setCheckable(True)

            button.clicked.connect(
                lambda _checked=False, command=name: self.command_requested.emit(
                    command
                )
            )
            self.buttons[name] = button
            if name == "metadata":
                lookup = MetadataButton(button)
                self.provider_selector = lookup.provider_selector
                transport.addWidget(lookup)
            else:
                transport.addWidget(button)

        menu = QMenu(self.provider_selector)
        group = QActionGroup(menu)
        self.provider_actions: dict[str, QAction] = {}
        for provider in PROVIDERS:
            label = provider.name
            if not provider.available:
                label += " (not available yet)"
            action = menu.addAction(icon(f"provider-{provider.identifier}"), label)
            action.setCheckable(True)
            action.setEnabled(provider.available)
            action.triggered.connect(
                lambda _checked=False, selected=provider.identifier: (
                    self.provider_selected.emit(selected)
                )
            )
            group.addAction(action)
            self.provider_actions[provider.identifier] = action
        self.provider_selector.setMenu(menu)
        self.set_metadata_provider("musicbrainz")

        transport.addStretch()
        layout.addLayout(transport)
        layout.addStretch()

    def set_metadata_provider(self, identifier: str) -> None:
        provider = provider_info(identifier)
        button = self.buttons["metadata"]
        button.setIcon(icon(f"provider-{identifier}"))
        button.setToolTip(f"Get CD information · {provider.name}")
        button.setAccessibleName(f"Get CD information from {provider.name}")
        self.provider_selector.setToolTip(f"Choose metadata provider · {provider.name}")
        self.provider_actions[identifier].setChecked(True)

    def set_disc_available(self, available: bool) -> None:
        self.selector.setItemText(
            0, "Demonstration CD drive" if available else "No CD drive connected"
        )

        for button in self.buttons.values():
            button.setEnabled(available)
