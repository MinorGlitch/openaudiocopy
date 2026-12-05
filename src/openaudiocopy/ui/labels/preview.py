"""The label as it will print: on a disc, or at its place on a label sheet."""

from dataclasses import replace

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from openaudiocopy.core.labels.design import MAX_ZOOM, MIN_ZOOM, LabelDesign
from openaudiocopy.core.labels.geometry import DISC_DIAMETER, SheetLayout

from .render import paint_disc, paint_guides, paint_hole, paint_label

BACKDROP = QColor("#1d2023")
MARGIN = 24
# Each wheel step zooms by this factor.
ZOOM_STEP = 1.08


class LabelPreview(QWidget):
    """Draws the label to scale; dragging moves the image, the wheel zooms."""

    design_changed = Signal(object)
    slot_chosen = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(420, 420)
        self.setMouseTracking(False)
        self.setAccessibleName("Label preview")
        self.design = LabelDesign()
        self.image: QImage | None = None
        self.sheet: SheetLayout | None = None
        self.slot = 0
        self.used: frozenset[int] = frozenset()
        self._dragging: QPointF | None = None

    def show_label(
        self,
        design: LabelDesign,
        image: QImage | None,
        *,
        sheet: SheetLayout | None,
        slot: int,
        used: frozenset[int],
    ) -> None:
        self.design, self.image = design, image
        self.sheet, self.slot, self.used = sheet, slot, used
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), BACKDROP)
        if self.sheet is None:
            self._paint_disc(painter)
        else:
            self._paint_sheet(painter, self.sheet)
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        position = event.position()
        if self.sheet is not None:
            chosen = self._slot_at(self.sheet, position)
            if chosen is not None and chosen != self.slot:
                self.slot_chosen.emit(chosen)
                return
        self._dragging = position

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging is None:
            return
        position = event.position()
        moved = (position - self._dragging) / self._scale()
        self._dragging = position
        x = max(-DISC_DIAMETER, min(DISC_DIAMETER, self.design.pan[0] + moved.x()))
        y = max(-DISC_DIAMETER, min(DISC_DIAMETER, self.design.pan[1] + moved.y()))
        self.design_changed.emit(replace(self.design, pan=(x, y)))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._dragging = None

    def wheelEvent(self, event: QWheelEvent) -> None:
        steps = event.angleDelta().y() / 120
        if not steps:
            return
        zoom = self.design.zoom * ZOOM_STEP**steps
        zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
        self.design_changed.emit(replace(self.design, zoom=zoom))

    def _scale(self) -> float:
        """Widget pixels per millimetre."""
        if self.sheet is None:
            side = min(self.width(), self.height()) - 2 * MARGIN
            return max(1.0, side / DISC_DIAMETER)
        return self._page(self.sheet)[1]

    def _paint_disc(self, painter: QPainter) -> None:
        scale = self._scale()
        centre = QPointF(self.width() / 2, self.height() / 2)
        paint_disc(painter, centre, scale)
        paint_label(painter, centre, scale, self.image, self.design)
        paint_hole(painter, centre, scale, BACKDROP)
        paint_guides(painter, centre, scale, self.design)

    def _page(self, sheet: SheetLayout) -> tuple[QRectF, float]:
        width, height = sheet.page
        scale = min(
            (self.width() - 2 * MARGIN) / width, (self.height() - 2 * MARGIN) / height
        )
        page = QRectF(0, 0, width * scale, height * scale)
        page.moveCenter(QPointF(self.width() / 2, self.height() / 2))
        return page, scale

    def _centre(self, sheet: SheetLayout, slot: int) -> QPointF:
        page, scale = self._page(sheet)
        x, y = sheet.centres[slot]
        return page.topLeft() + QPointF(x, y) * scale

    def _slot_at(self, sheet: SheetLayout, position: QPointF) -> int | None:
        scale = self._page(sheet)[1]
        for slot in range(len(sheet.centres)):
            distance = position - self._centre(sheet, slot)
            radius = sheet.diameter / 2 * scale
            if distance.x() ** 2 + distance.y() ** 2 <= radius**2:
                return slot
        return None

    def _paint_sheet(self, painter: QPainter, sheet: SheetLayout) -> None:
        page, scale = self._page(sheet)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor("#6c737a"))
        painter.setBrush(QColor("#f5f5f2"))
        painter.drawRect(page)

        radius = sheet.diameter / 2 * scale
        for slot in range(len(sheet.centres)):
            centre = self._centre(sheet, slot)
            if slot == self.slot:
                paint_label(painter, centre, scale, self.image, self.design)
                paint_hole(painter, centre, scale, QColor("#f5f5f2"), sheet.hole)
                painter.setPen(QPen(QColor("#3d8fd1"), 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(centre, radius + 3, radius + 3)
                continue
            used = slot in self.used
            painter.setPen(QPen(QColor("#b9b6ad"), 1, Qt.PenStyle.DashLine))
            painter.setBrush(QColor("#e4e2dc") if used else Qt.BrushStyle.NoBrush)
            painter.drawEllipse(centre, radius, radius)
            painter.setPen(QColor("#8d8a82"))
            painter.drawText(
                QRectF(centre.x() - 60, centre.y() - 10, 120, 20),
                Qt.AlignmentFlag.AlignCenter,
                "Used" if used else "Free",
            )
