"""Channel-aware operation markers, cached separately from audio analysis."""

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from .canvas_layers import CanvasGeometry, new_image

COLORS = {
    "pop": "#ffb45e",
    "preview": "#a896ff",
    "noise": "#74d6bc",
    "comparison": "#f17f98",
}
HIT_WIDTH = 12


@dataclass(frozen=True)
class CanvasMark:
    start: int
    end: int
    label: str
    kind: str
    channels: int = 3

    def __post_init__(self) -> None:
        if type(self.start) is not int or type(self.end) is not int:
            raise ValueError("Marker positions must be whole stereo samples")
        if self.start < 0 or self.end < self.start:
            raise ValueError("Invalid audio marker interval")
        if self.channels not in (1, 2, 3):
            raise ValueError("An audio marker needs one or both channels")
        if not isinstance(self.label, str) or not isinstance(self.kind, str):
            raise ValueError("Audio marker labels and kinds must be text")


@dataclass
class MarkDisplay:
    image: QImage
    geometry: CanvasGeometry
    tooltips: dict[tuple[int, int], tuple[tuple[str, ...], int]]

    def tooltip(self, x: float, y: float) -> str:
        for _kind, channel, pane in self.geometry.panes:
            if pane.contains(QPointF(x, y)):
                labels, count = self.tooltips.get(
                    (channel, math.floor(x / HIT_WIDTH)), ((), 0)
                )
                text = "\n".join(labels)
                if count > len(labels):
                    text += f"\n{count - len(labels)} more markers"
                return text
        return ""


def render_marks(
    geometry: CanvasGeometry,
    marks: tuple[CanvasMark, ...],
    font: QFont,
    ratio: float,
) -> MarkDisplay:
    if not marks:
        return MarkDisplay(QImage(), geometry, {})
    image = new_image(geometry, ratio)
    grouped: dict[tuple[int, str], list[tuple[int, int, str]]] = {}
    labels: dict[tuple[int, int], list[str]] = {}
    counts: dict[tuple[int, int], int] = {}
    area = geometry.area
    for mark in marks:
        if mark.end < geometry.first or mark.start >= geometry.end:
            continue
        left = math.floor(max(area.left(), geometry.x(mark.start)))
        right = math.ceil(min(area.right(), geometry.x(mark.end)))
        right = max(left + 1, right)
        for channel in (0, 1):
            if not mark.channels & (1 << channel):
                continue
            grouped.setdefault((channel, mark.kind), []).append(
                (left, right, mark.label)
            )
            for bucket in range((left - 3) // HIT_WIDTH, (right + 3) // HIT_WIDTH + 1):
                key = channel, bucket
                counts[key] = counts.get(key, 0) + 1
                visible = labels.setdefault(key, [])
                if len(visible) < 8:
                    visible.append(mark.label)

    painter = QPainter(image)
    painter.setFont(font)
    for (channel, kind), intervals in grouped.items():
        merged: list[tuple[int, int, str, int]] = []
        for left, right, label in sorted(intervals):
            if merged and left <= merged[-1][1] + 1:
                before, stop, original_label, count = merged[-1]
                merged[-1] = before, max(stop, right), original_label, count + 1
            else:
                merged.append((left, right, label, 1))
        colour = QColor(COLORS.get(kind, "#7fc7dd"))
        tint = QColor(colour)
        tint.setAlpha(34)
        for _pane_kind, pane_channel, pane in geometry.panes:
            if pane_channel != channel:
                continue
            painter.save()
            painter.setClipRect(pane)
            for left, right, label, count in merged:
                painter.fillRect(
                    QRectF(left, pane.top(), right - left, pane.height()), tint
                )
                painter.setPen(QPen(colour, 1, Qt.PenStyle.DashLine))
                for x in (left, right):
                    painter.drawLine(QPointF(x, pane.top()), QPointF(x, pane.bottom()))
                if right - left >= 60:
                    if count > 1:
                        label = f"{kind.title()}: {count}"
                    painter.setPen(colour)
                    painter.drawText(
                        QRectF(left + 4, pane.bottom() - 20, right - left - 8, 18),
                        Qt.AlignmentFlag.AlignLeft,
                        label,
                    )
            painter.restore()
    painter.end()
    return MarkDisplay(
        image,
        geometry,
        {key: (tuple(text), counts[key]) for key, text in labels.items()},
    )
