"""Consistent icon buttons for editor transport and navigation."""

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QToolButton

from openaudiocopy.ui.icons import icon

TOOL_STYLE = """
QToolButton { border: 1px solid transparent; border-radius: 4px; padding: 4px;
              background: transparent; }
QToolButton:hover { background: palette(midlight); border-color: palette(mid); }
QToolButton:pressed, QToolButton:checked { background: palette(highlight);
                                        border-color: palette(mid); }
QToolButton:focus { border-color: palette(highlight); }
"""


def tool_button(name: str, label: str, *, checkable: bool = False) -> QToolButton:
    button = QToolButton()
    button.setIcon(icon(name))
    button.setIconSize(QSize(22, 22))
    button.setFixedSize(34, 34)
    button.setAutoRaise(True)
    button.setStyleSheet(TOOL_STYLE)
    button.setToolTip(label)
    button.setAccessibleName(label)
    button.setCheckable(checkable)
    return button
