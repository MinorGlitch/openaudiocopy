"""Prepare plot pixels and labels outside the canvas repaint path."""

from dataclasses import dataclass

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.spectral import PeakEnvelope, SpectralImage, sox_palette
from openaudiocopy.core.spectral.model import PeakStrip

from .analysis import ViewRequest
from .axis_ticks import frequency_ticks, time_ticks


@dataclass(frozen=True)
class CanvasGeometry:
    width: int
    height: int
    first: int
    end: int
    mode: str
    channels: int = 3

    @property
    def area(self) -> QRectF:
        return QRectF(64, 10, max(1, self.width - 140), max(1, self.height - 38))

    def x(self, frame: float) -> float:
        area = self.area
        return area.left() + (frame - self.first) * area.width() / max(
            1, self.end - self.first
        )

    @property
    def panes(self) -> tuple[tuple[str, int, QRectF], ...]:
        area = self.area
        kinds = ("Waveform", "Spectrogram") if self.mode == "Both" else (self.mode,)
        channels = tuple(
            channel for channel in (0, 1) if self.channels & (1 << channel)
        )
        count = len(kinds) * len(channels)
        height = (area.height() - 14 * (count - 1)) / count
        result = []
        for channel in channels:
            for kind in kinds:
                top = area.top() + len(result) * (height + 14)
                result.append(
                    (kind, channel, QRectF(area.left(), top, area.width(), height))
                )
        return tuple(result)


def new_image(geometry: CanvasGeometry, ratio: float) -> QImage:
    image = QImage(
        max(1, round(geometry.width * ratio)),
        max(1, round(geometry.height * ratio)),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    return image


def background(geometry: CanvasGeometry, ratio: float) -> QImage:
    image = new_image(geometry, ratio)
    image.fill(QColor("#101010"))
    painter = QPainter(image)
    for _kind, _channel, pane in geometry.panes:
        painter.fillRect(pane, QColor("#000000"))
    painter.end()
    return image


def reproject(
    image: QImage,
    geometry: CanvasGeometry,
    previous: QImage,
    old_geometry: CanvasGeometry,
) -> None:
    """Keep prior pixels at their audio positions until replacement strips arrive."""
    first = max(geometry.first, old_geometry.first)
    end = min(geometry.end, old_geometry.end)
    if first >= end:
        return
    painter = QPainter(image)
    ratio = previous.devicePixelRatio()
    old_panes = {(kind, channel): pane for kind, channel, pane in old_geometry.panes}
    for kind, channel, pane in geometry.panes:
        old = old_panes.get((kind, channel))
        if old is None:
            continue
        target = QRectF(
            geometry.x(first),
            pane.top(),
            geometry.x(end) - geometry.x(first),
            pane.height(),
        )
        source = QRectF(
            old_geometry.x(first) * ratio,
            old.top() * ratio,
            (old_geometry.x(end) - old_geometry.x(first)) * ratio,
            old.height() * ratio,
        )
        painter.save()
        painter.setClipRect(pane)
        painter.drawImage(target, previous, source)
        painter.restore()
    painter.end()


def spectral_pixels(raster: SpectralImage) -> QImage:
    return QImage(
        raster.rgb,
        raster.width,
        raster.height,
        raster.stride,
        QImage.Format.Format_RGB888,
    ).copy()


def paint_peaks(
    painter: QPainter,
    geometry: CanvasGeometry,
    peaks: PeakEnvelope | PeakStrip,
    cancel: CancellationToken | None = None,
    *,
    erase: bool = True,
) -> QRectF:
    first = peaks.frame_range(0)[0]
    end = peaks.frame_range(peaks.columns - 1)[1]
    area = geometry.area
    xscale = area.width() / max(1, geometry.end - geometry.first)
    xorigin = area.left() - geometry.first * xscale
    dirty = QRectF()
    for kind, channel, pane in geometry.panes:
        if kind != "Waveform":
            continue
        if cancel:
            cancel.check()
        patch = QRectF(
            geometry.x(first),
            pane.top(),
            geometry.x(end) - geometry.x(first),
            pane.height(),
        ).intersected(pane)
        if patch.isEmpty():
            continue
        dirty = dirty.united(patch)
        painter.save()
        painter.setClipRect(pane)
        if erase:
            painter.fillRect(patch, QColor("#000000"))
        painter.setPen(QPen(QColor("#74bbb0"), 1))
        values = peaks.left if channel == 0 else peaks.right
        mid = pane.center().y()
        scale = pane.height() / 65536
        lines = []
        for column, (low, high) in enumerate(values):
            start, stop = peaks.frame_range(column)
            center = xorigin + (start + stop) / 2 * xscale
            lines.append(QLineF(center, mid - high * scale, center, mid - low * scale))
        painter.drawLines(lines)
        painter.setPen(QColor("#465451"))
        painter.drawLine(
            QPointF(patch.left(), pane.center().y()),
            QPointF(patch.right(), pane.center().y()),
        )
        painter.restore()
    return dirty


def paint_spectrum(
    painter: QPainter,
    geometry: CanvasGeometry,
    image: QImage,
    columns: tuple[tuple[float, float], ...],
    cancel: CancellationToken | None = None,
) -> QRectF:
    dirty = QRectF()
    if not columns:
        return dirty
    first, end = columns[0][0], columns[-1][1]
    channel_height = image.height() // 2
    area = geometry.area
    xscale = area.width() / max(1, geometry.end - geometry.first)
    xorigin = area.left() - geometry.first * xscale
    for kind, channel, pane in geometry.panes:
        if kind != "Spectrogram":
            continue
        if cancel:
            cancel.check()
        patch = QRectF(
            geometry.x(first),
            pane.top(),
            geometry.x(end) - geometry.x(first),
            pane.height(),
        ).intersected(pane)
        if patch.isEmpty():
            continue
        dirty = dirty.united(patch)
        painter.save()
        # Image cells already bound each update. A fractional strip clip can round
        # inward and leave a one-pixel seam between two adjacent strips.
        painter.setClipRect(pane)
        for column, (start, stop) in enumerate(columns):
            if stop <= geometry.first or start >= geometry.end:
                continue
            target = QRectF(
                xorigin + start * xscale,
                pane.top(),
                (stop - start) * xscale,
                pane.height(),
            )
            source = QRectF(column, channel * channel_height, 1, channel_height)
            painter.drawImage(target, image, source)
        painter.restore()
    return dirty


def axes(
    geometry: CanvasGeometry,
    request: ViewRequest,
    averaged: bool,
    font: QFont,
    ratio: float,
) -> QImage:
    image = new_image(geometry, ratio)
    painter = QPainter(image)
    painter.setFont(font)
    metrics = QFontMetricsF(font)
    label_height = metrics.height()
    area = geometry.area
    for kind, channel, pane in geometry.panes:
        painter.setPen(QColor("#cccccc"))
        painter.drawRect(pane)
        label = "Left" if channel == 0 else "Right"
        channel_label = QRectF(pane.left() + 6, pane.top() + 4, 42, 18)
        painter.fillRect(channel_label, QColor(0, 0, 0, 180))
        painter.drawText(channel_label, Qt.AlignmentFlag.AlignLeft, label)
        if kind == "Spectrogram":
            for tick in frequency_ticks(request.frequency, pane.height(), label_height):
                y = pane.bottom() - tick.position * pane.height()
                painter.drawText(
                    QRectF(4, y - label_height / 2, 52, label_height),
                    Qt.AlignmentFlag.AlignRight,
                    tick.label,
                )
        else:
            painter.drawText(
                QRectF(5, pane.center().y() - 8, 50, 16),
                Qt.AlignmentFlag.AlignRight,
                "0",
            )
    painter.setPen(QColor("#eeeeee"))
    for tick in time_ticks(
        geometry.first, geometry.end, area.width(), metrics.horizontalAdvance
    ):
        label_width = metrics.horizontalAdvance(tick.label)
        x = area.left() + tick.position * area.width()
        left = max(area.left(), min(area.right() - label_width, x - label_width / 2))
        painter.drawLine(QPointF(x, area.bottom()), QPointF(x, area.bottom() + 3))
        painter.drawText(
            QRectF(left, area.bottom() + 4, label_width, label_height),
            Qt.AlignmentFlag.AlignCenter,
            tick.label,
        )
    if geometry.mode != "Waveform":
        _legend(painter, area)
    painter.end()
    return image


def _legend(painter: QPainter, area: QRectF) -> None:
    palette = sox_palette()
    for index, colour in enumerate(reversed(palette)):
        y = area.top() + index * area.height() / len(palette)
        painter.fillRect(
            QRectF(area.right() + 15, y, 14, area.height() / len(palette) + 1),
            QColor(*colour),
        )
    painter.setPen(QColor("#eeeeee"))
    for level in (0, -30, -60, -90, -120):
        y = area.top() - level / 120 * area.height()
        painter.drawText(QRectF(area.right() + 33, y - 8, 40, 16), str(level))
    painter.drawText(QRectF(area.right() + 9, area.bottom() + 4, 65, 18), "dBFS")


def overlays(
    painter: QPainter,
    geometry: CanvasGeometry,
    selection: tuple[int, int],
    playhead: int | None,
) -> None:
    area = geometry.area
    painter.save()
    painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
    start, end = selection
    if end > start:
        painter.fillRect(
            QRectF(
                geometry.x(start),
                area.top(),
                geometry.x(end) - geometry.x(start),
                area.height(),
            ),
            QColor(110, 190, 220, 48),
        )
    painter.setPen(QPen(QColor("#c3e8ff"), 1))
    for frame in (start, end):
        painter.drawLine(
            QPointF(geometry.x(frame), area.top()),
            QPointF(geometry.x(frame), area.bottom()),
        )
    if playhead is not None:
        painter.setPen(QPen(QColor("#ffffff"), 2))
        painter.drawLine(
            QPointF(geometry.x(playhead), area.top()),
            QPointF(geometry.x(playhead), area.bottom()),
        )
    painter.restore()
