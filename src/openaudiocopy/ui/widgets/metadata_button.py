"""A joined lookup button with separate, accessible provider selection."""

from typing import Protocol, cast

from PySide6.QtCore import QSize
from PySide6.QtGui import QPaintEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QStyle,
    QStyleOptionToolButton,
    QStylePainter,
    QToolButton,
    QWidget,
)

from openaudiocopy.ui.icons import icon


class _ToolButtonOption(Protocol):
    # PySide6 6.12 stubs incorrectly type this public field as EllipsisType.
    features: QStyleOptionToolButton.ToolButtonFeature


class ProviderSelector(QToolButton):
    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        # Keep native popup interaction, but draw the same native button as its
        # neighbours. The explicit SVG replaces platform-specific menu arrows.
        cast(
            _ToolButtonOption, option
        ).features = QStyleOptionToolButton.ToolButtonFeature.None_
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ToolButton, option)


class MetadataButton(QWidget):
    def __init__(self, lookup: QToolButton) -> None:
        super().__init__()
        self.setObjectName("metadata_lookup")
        self.setFixedHeight(30)
        self.provider_selector = ProviderSelector()
        self.provider_selector.setObjectName("metadata_provider_selector")
        self.provider_selector.setFixedSize(24, 30)
        self.provider_selector.setIcon(icon("chevron-down"))
        self.provider_selector.setIconSize(QSize(12, 12))
        self.provider_selector.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup
        )
        self.provider_selector.setAccessibleName("Choose metadata provider")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(lookup)
        layout.addWidget(self.provider_selector)
