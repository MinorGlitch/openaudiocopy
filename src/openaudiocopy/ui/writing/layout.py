"""A sector-position overview of the same disc plan used by the writer."""

from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QMouseEvent, QPainter, QPaintEvent, QPalette, QPen
from PySide6.QtWidgets import QToolTip, QWidget

from openaudiocopy.core.writing.model import WritePlan

from .dialogs import cd_time


class DiscLayoutView(QWidget):
    selected = Signal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.plan: WritePlan | None = None
        self.selection: tuple[int, int] | None = None
        self.setMinimumHeight(78)
        self.setMaximumHeight(100)
        self.setMouseTracking(True)
        self.setAccessibleName("Graphical CD layout")

    def set_plan(self, plan: WritePlan | None) -> None:
        self.plan = plan
        self.selection = None
        self.update()

    def select(self, track: int, index: int) -> None:
        self.selection = track, index
        self.update()

    def _area(self) -> QRectF:
        return QRectF(1, 5, max(1, self.width() - 2), max(20, self.height() - 30))

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        palette = self.palette()
        area = self._area()
        painter.fillRect(area, palette.brush(QPalette.ColorRole.Base))
        painter.setPen(palette.color(QPalette.ColorRole.Mid))
        painter.drawRect(area)
        plan = self.plan
        if plan is None:
            painter.setPen(palette.color(QPalette.ColorRole.PlaceholderText))
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, "Empty layout")
            return

        scale = area.width() / max(1, plan.lead_out)
        for row, track in enumerate(plan.tracks):
            left = max(0, track.start)
            rect = QRectF(
                area.left() + left * scale,
                area.top(),
                (track.end - left) * scale,
                area.height(),
            )
            color = palette.color(QPalette.ColorRole.Highlight)
            color.setAlpha(125 if self.selection and self.selection[0] == row else 65)
            painter.fillRect(rect, color)
            if track.index_one > left:
                gap = QRectF(
                    rect.left(),
                    rect.top(),
                    (track.index_one - left) * scale,
                    rect.height(),
                )
                painter.fillRect(gap, palette.brush(QPalette.ColorRole.Midlight))
            painter.setPen(palette.color(QPalette.ColorRole.Mid))
            painter.drawRect(rect)
            if rect.width() > 28:
                painter.setPen(palette.color(QPalette.ColorRole.Text))
                painter.drawText(
                    rect, Qt.AlignmentFlag.AlignCenter, f"{track.number:02d}"
                )
            for index, sector in ((1, track.index_one), *enumerate(track.indices, 2)):
                x = area.left() + sector * scale
                selected = self.selection == (row, index)
                painter.setPen(
                    QPen(
                        palette.color(
                            QPalette.ColorRole.Highlight
                            if selected
                            else QPalette.ColorRole.Text
                        ),
                        2 if selected else 1,
                    )
                )
                painter.drawLine(
                    QPoint(round(x), 5), QPoint(round(x), round(area.bottom()))
                )

        painter.setPen(palette.color(QPalette.ColorRole.Text))
        labels = QRectF(0, area.bottom() + 4, self.width(), 20)
        painter.drawText(labels, Qt.AlignmentFlag.AlignLeft, "00:00.00")
        painter.drawText(labels, Qt.AlignmentFlag.AlignRight, cd_time(plan.lead_out))

    def _position(self, event: QMouseEvent) -> tuple[int, int, int] | None:
        plan = self.plan
        area = self._area()
        if plan is None or not area.contains(event.position()):
            return None
        sector = int(
            (event.position().x() - area.left()) / area.width() * plan.lead_out
        )
        for row, track in enumerate(plan.tracks):
            if max(0, track.start) <= sector < track.end:
                index = 0
                for number, start in (
                    (1, track.index_one),
                    *enumerate(track.indices, 2),
                ):
                    if sector >= start:
                        index = number
                return row, index, sector
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        position = self._position(event)
        if position is not None and event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(position[0], position[1])
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        position = self._position(event)
        if position is not None:
            track, index, sector = position
            QToolTip.showText(
                event.globalPosition().toPoint(),
                f"Track {track + 1:02d} · INDEX {index:02d} · {cd_time(sector)}",
                self,
            )
        super().mouseMoveEvent(event)
