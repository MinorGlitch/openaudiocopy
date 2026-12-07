"""A sector-position overview of the same disc plan used by the writer.

As in EAC's Graphical CD Layout, the graph has a time ruler under it, can be
zoomed, follows playback with a cursor, and moves one track ("stream") at a
time by dragging it to another position.
"""

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QDropEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QPolygon,
    QWheelEvent,
)
from PySide6.QtWidgets import QAbstractItemView, QTableWidget, QToolTip, QWidget

from openaudiocopy.core.writing.model import WritePlan

from .dialogs import cd_time

RULER_HEIGHT = 18
MAX_ZOOM = 256
DRAG_DISTANCE = 6
# Ruler steps in sectors: from one second up to ten minutes.
RULER_STEPS = (75, 150, 375, 750, 1500, 2250, 4500, 9000, 22500, 45000)
# The least space between two ruler labels, in pixels.
RULER_LABEL_GAP = 8


class DiscLayoutView(QWidget):
    clicked = Signal(int, int, int, object)
    move_requested = Signal(int, int)
    move_refused = Signal()
    view_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.plan: WritePlan | None = None
        self.selection: set[tuple[int, int]] = set()
        self.play_sector: int | None = None
        self.zoom = 1
        self.view_start = 0
        self._press: tuple[int, float] | None = None
        self._drop: int | None = None

        self.setMinimumHeight(78 + RULER_HEIGHT)
        self.setMaximumHeight(100 + RULER_HEIGHT)
        self.setMouseTracking(True)
        self.setAccessibleName("Graphical CD layout")

    # Plan, selection and playback position

    def set_plan(self, plan: WritePlan | None) -> None:
        self.plan = plan
        self.selection = set()
        self.play_sector = None
        self._press = None
        self._drop = None
        self._clamp_view()
        self.update()
        self.view_changed.emit()

    def select(self, selection: set[tuple[int, int]]) -> None:
        self.selection = set(selection)
        self.update()

    def set_play_sector(self, sector: int | None) -> None:
        self.play_sector = sector
        visible = (
            self.view_start <= (sector or 0) < self.view_start + self.visible_sectors
        )
        if sector is not None and not visible:
            # Keep the playing position in view while zoomed.
            self.set_view_start(sector - self.visible_sectors // 10)
        self.update()

    # Zoom and scrolling

    @property
    def total_sectors(self) -> int:
        return 1 if self.plan is None else max(1, self.plan.lead_out)

    @property
    def visible_sectors(self) -> int:
        return max(1, self.total_sectors // self.zoom)

    def set_zoom(self, zoom: int, *, around: int | None = None) -> None:
        zoom = max(1, min(MAX_ZOOM, zoom))
        if zoom == self.zoom:
            return
        centre = around
        if centre is None:
            centre = self.view_start + self.visible_sectors // 2
        self.zoom = zoom
        self.view_start = centre - self.visible_sectors // 2
        self._clamp_view()
        self.update()
        self.view_changed.emit()

    def zoom_in(self) -> None:
        self.set_zoom(self.zoom * 2, around=self._selected_sector())

    def zoom_out(self) -> None:
        self.set_zoom(self.zoom // 2, around=self._selected_sector())

    def set_view_start(self, sector: int) -> None:
        start = self.view_start
        self.view_start = sector
        self._clamp_view()
        if self.view_start != start:
            self.update()
            self.view_changed.emit()

    def _clamp_view(self) -> None:
        if self.plan is None:
            self.zoom = 1
            self.view_start = 0
            return
        latest = max(0, self.total_sectors - self.visible_sectors)
        self.view_start = max(0, min(self.view_start, latest))

    def _selected_sector(self) -> int | None:
        if self.plan is None or not self.selection:
            return None
        row, _index = min(self.selection)
        track = self.plan.tracks[row]
        return (max(0, track.start) + track.end) // 2

    # Geometry

    def _area(self) -> QRectF:
        height = max(20, self.height() - 10 - RULER_HEIGHT)
        return QRectF(1, 5, max(1, self.width() - 2), height)

    def _x(self, sector: int) -> float:
        area = self._area()
        offset = (sector - self.view_start) / self.visible_sectors
        return area.left() + offset * area.width()

    def _sector(self, x: float) -> int:
        area = self._area()
        offset = (x - area.left()) / area.width()
        return self.view_start + int(offset * self.visible_sectors)

    # Painting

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

        painter.setClipRect(area)
        selected_tracks = {row for row, _index in self.selection}
        for row in range(len(plan.tracks)):
            self._paint_track(painter, row, row in selected_tracks)
        self._paint_markers(painter)
        painter.setClipping(False)
        self._paint_ruler(painter)

    def _paint_track(self, painter: QPainter, row: int, selected: bool) -> None:
        assert self.plan is not None
        palette = self.palette()
        area = self._area()
        track = self.plan.tracks[row]
        left = max(0, track.start)
        rect = QRectF(
            self._x(left),
            area.top(),
            self._x(track.end) - self._x(left),
            area.height(),
        )

        color = palette.color(QPalette.ColorRole.Highlight)
        color.setAlpha(125 if selected else 65)
        painter.fillRect(rect, color)
        if track.index_one > left:
            gap = QRectF(
                rect.left(),
                rect.top(),
                self._x(track.index_one) - rect.left(),
                rect.height(),
            )
            painter.fillRect(gap, palette.brush(QPalette.ColorRole.Midlight))
        painter.setPen(palette.color(QPalette.ColorRole.Mid))
        painter.drawRect(rect)
        if rect.width() > 28:
            painter.setPen(palette.color(QPalette.ColorRole.Text))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"{track.number:02d}")

        for index, sector in ((1, track.index_one), *enumerate(track.indices, 2)):
            x = round(self._x(sector))
            marked = (row, index) in self.selection
            role = QPalette.ColorRole.Highlight if marked else QPalette.ColorRole.Text
            painter.setPen(QPen(palette.color(role), 2 if marked else 1))
            painter.drawLine(QPoint(x, 5), QPoint(x, round(area.bottom())))

    def _paint_markers(self, painter: QPainter) -> None:
        assert self.plan is not None
        palette = self.palette()
        area = self._area()
        if self._drop is not None:
            tracks = self.plan.tracks
            sector = (
                tracks[self._drop].start
                if self._drop < len(tracks)
                else (self.plan.lead_out)
            )
            x = round(self._x(max(0, sector)))
            painter.setPen(QPen(palette.color(QPalette.ColorRole.Highlight), 3))
            painter.drawLine(QPoint(x, 5), QPoint(x, round(area.bottom())))
        if self.play_sector is not None:
            x = round(self._x(self.play_sector))
            color = palette.color(QPalette.ColorRole.WindowText)
            painter.setPen(QPen(color, 2))
            painter.drawLine(QPoint(x, 2), QPoint(x, round(area.bottom()) + 3))
            # A head on the cursor tells it apart from the index lines.
            painter.setBrush(color)
            painter.drawPolygon(
                QPolygon([QPoint(x - 5, 5), QPoint(x + 5, 5), QPoint(x, 11)])
            )

    def _paint_ruler(self, painter: QPainter) -> None:
        area = self._area()
        top = area.bottom() + 2
        painter.setPen(self.palette().color(QPalette.ColorRole.Text))

        for x in self._ruler_ticks():
            painter.drawLine(QPointF(x, top), QPointF(x, top + 4))
        for label, text in self.ruler_labels():
            painter.drawText(label, Qt.AlignmentFlag.AlignCenter, text)

    def _ruler_step(self) -> int:
        """The smallest step that leaves room for a label between ticks."""
        label_width = self.fontMetrics().horizontalAdvance("00:00.00") + 12
        for step in RULER_STEPS:
            if step / self.visible_sectors * self._area().width() >= label_width:
                return step
        return RULER_STEPS[-1]

    def _ruler_sectors(self) -> list[int]:
        step = self._ruler_step()
        area = self._area()
        sectors = []
        sector = (self.view_start // step) * step
        while sector <= self.view_start + self.visible_sectors:
            if area.left() <= self._x(sector) <= area.right():
                sectors.append(sector)
            sector += step
        return sectors

    def _ruler_ticks(self) -> list[float]:
        return [self._x(sector) for sector in self._ruler_sectors()]

    def ruler_labels(self) -> list[tuple[QRectF, str]]:
        """The ruler's time labels and where they are drawn.

        A label at an edge is pushed inward and can then reach its neighbour;
        the neighbour's label is left out, and its tick stays.
        """
        area = self._area()
        top = area.bottom() + 5
        labels: list[tuple[QRectF, str]] = []
        drawn_right = float("-inf")
        for sector in self._ruler_sectors():
            text = cd_time(sector)
            width = self.fontMetrics().horizontalAdvance(text)
            label = QRectF(self._x(sector) - width / 2, top, width, 14)
            if label.left() < area.left():
                label.moveLeft(area.left())
            elif label.right() > area.right():
                label.moveRight(area.right())

            if label.left() >= drawn_right + RULER_LABEL_GAP:
                labels.append((label, text))
                drawn_right = label.right()
        return labels

    # Mouse

    def _position(self, point: QPointF) -> tuple[int, int, int] | None:
        plan = self.plan
        if plan is None or not self._area().contains(point):
            return None
        sector = self._sector(point.x())
        for row, track in enumerate(plan.tracks):
            if max(0, track.start) <= sector < track.end:
                return row, track.index_at(sector), sector
        return None

    def _drop_row(self, x: float) -> int:
        """The track position a dragged track would be inserted before."""
        assert self.plan is not None
        sector = self._sector(x)
        for row, track in enumerate(self.plan.tracks):
            if sector < (max(0, track.start) + track.end) // 2:
                return row
        return len(self.plan.tracks)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        position = self._position(event.position())
        if position is None or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        row, index, sector = position
        self._press = (row, event.position().x())
        self.clicked.emit(row, index, sector, event.modifiers())
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            row, x = self._press
            if self._drop is not None or abs(event.position().x() - x) >= DRAG_DISTANCE:
                self._drop = self._drop_row(event.position().x())
                self.update()
                return

        position = self._position(event.position())
        if position is not None:
            track, index, sector = position
            QToolTip.showText(
                event.globalPosition().toPoint(),
                f"Track {track + 1:02d} · INDEX {index:02d} · {cd_time(sector)}",
                self,
            )
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        press, drop = self._press, self._drop
        self._press = None
        self._drop = None
        if press is None or drop is None:
            super().mouseReleaseEvent(event)
            return

        self.update()
        event.accept()
        if len({row for row, _index in self.selection}) > 1:
            self.move_refused.emit()
            return
        row = press[0]
        if drop not in (row, row + 1):
            self.move_requested.emit(row, drop)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self.plan is None or self.zoom == 1:
            super().wheelEvent(event)
            return
        steps = event.angleDelta().y() // 120 or event.angleDelta().x() // 120
        self.set_view_start(self.view_start - steps * self.visible_sectors // 10)
        event.accept()


class LayoutTable(QTableWidget):
    """The CD Layout list. Dragging selected rows moves their tracks.

    The list is rebuilt from the layout after every change, so a drop only
    reports where it landed: the table row it lands before.
    """

    rows_dropped = Signal(int)

    def __init__(self, rows: int, columns: int, parent: QWidget | None = None) -> None:
        super().__init__(rows, columns, parent)

        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(True)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.source() is not self:
            event.ignore()
            return

        y = round(event.position().y())
        row = self.rowAt(y)
        if row < 0:
            row = self.rowCount()
        elif y > self.visualRect(self.model().index(row, 0)).center().y():
            row += 1
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        self.rows_dropped.emit(row)
