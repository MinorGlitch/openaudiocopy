"""Multi-row property-sheet tabs, with native Qt painting and keyboard navigation."""

from functools import partial
from typing import Protocol, cast

from PySide6.QtCore import QEvent, Signal
from PySide6.QtGui import QKeySequence, QPaintEvent, QPalette, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QStackedWidget,
    QStyle,
    QStyleOptionTab,
    QStylePainter,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.ui.availability import unimplemented_color


class _TabOption(Protocol):
    state: QStyle.StateFlag
    palette: QPalette


class _TabRow(QTabBar):
    """Paint a row without a selected tab when another row owns the active page."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)

        self.active = False
        self.setExpanding(True)
        self.setUsesScrollButtons(False)
        self.setDrawBase(False)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QStylePainter(self)

        for index in range(self.count()):
            option = QStyleOptionTab()
            self.initStyleOption(option, index)
            # PySide6 6.12 stubs incorrectly type these public fields as EllipsisType.
            typed_option = cast(_TabOption, option)

            if not self.active:
                typed_option.state &= ~QStyle.StateFlag.State_Selected
            elif index == self.currentIndex():
                # Let the platform choose legible text on its selected-tab fill.
                typed_option.palette = self.palette()

            painter.drawControl(QStyle.ControlElement.CE_TabBarTab, option)


class PropertyTabs(QWidget):
    """Keep EAC's option tabs visible rather than hiding them behind scroll arrows."""

    currentChanged = Signal(int)

    def __init__(self, pages: list[tuple[str, QWidget]], *, row_size: int = 6) -> None:
        super().__init__()

        self._titles = [title for title, _ in pages]
        self._rows: list[_TabRow] = []
        self._row_size = row_size
        self._current = -1
        self._implementation_reason = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.stack = QStackedWidget()
        self.stack.setFrameShape(QFrame.Shape.StyledPanel)

        for start in range(0, len(pages), row_size):
            row = _TabRow(self)

            for title, page in pages[start : start + row_size]:
                row.addTab(title)
                self.stack.addWidget(page)

            row.tabBarClicked.connect(partial(self._select_row, start))
            row.currentChanged.connect(partial(self._select_row, start))
            self._rows.append(row)
            layout.addWidget(row)

        layout.addWidget(self.stack, 1)
        next_tab = QShortcut(QKeySequence("Ctrl+Tab"), self)

        previous_tab = QShortcut(QKeySequence("Ctrl+Shift+Tab"), self)
        next_tab.activated.connect(
            lambda: self.setCurrentIndex((self._current + 1) % self.count())
        )
        previous_tab.activated.connect(
            lambda: self.setCurrentIndex((self._current - 1) % self.count())
        )
        self.setCurrentIndex(0)

    def _select_row(self, start: int, index: int) -> None:
        if index >= 0:
            self.setCurrentIndex(start + index)

    def count(self) -> int:
        return self.stack.count()

    def mark_unimplemented(self, reason: str) -> None:
        self._implementation_reason = reason

        for row in self._rows:
            for index in range(row.count()):
                row.setTabTextColor(index, unimplemented_color(self.palette()))
                row.setTabToolTip(index, reason)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)

        if event.type() == QEvent.Type.PaletteChange and getattr(
            self,
            "_implementation_reason",
            "",
        ):
            self.mark_unimplemented(self._implementation_reason)

    def tabText(self, index: int) -> str:
        return self._titles[index]

    def widget(self, index: int) -> QWidget | None:
        return self.stack.widget(index)

    def currentIndex(self) -> int:
        return self._current

    def setCurrentIndex(self, index: int) -> None:
        if index == self._current or not 0 <= index < self.count():
            return

        self._current = index
        self.stack.setCurrentIndex(index)

        for row_index, row in enumerate(self._rows):
            row.active = row_index == index // self._row_size

            if row.active:
                row.setCurrentIndex(index % self._row_size)

            row.update()

        self.currentChanged.emit(index)
