"""Paint a disc label. The preview, the printer and the exported files all use
these functions, so what is shown is what prints."""

import math
from pathlib import Path

import numpy as np
from PySide6.QtCore import QMarginsF, QPointF, QSizeF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QPageLayout,
    QPageSize,
    QPainter,
    QPainterPath,
    QPdfWriter,
    QPen,
    QRadialGradient,
)
from PySide6.QtPrintSupport import QPrinter

from openaudiocopy.core.labels.design import LabelDesign
from openaudiocopy.core.labels.geometry import DISC_DIAMETER, HOLE_DIAMETER, SheetLayout
from openaudiocopy.core.labels.imaging import adjust_colours
from openaudiocopy.core.labels.saved import Alignment

MM_PER_INCH = 25.4
# Exported images are made for printing.
EXPORT_DPI = 600


def adjusted(image: QImage, design: LabelDesign) -> QImage:
    """The image with the design's colour adjustments applied."""
    rgba = _pixels(image)
    changed = adjust_colours(
        rgba, design.brightness, design.contrast, design.saturation
    )
    if changed is rgba:
        return image
    height, width = changed.shape[:2]
    data = np.ascontiguousarray(changed).tobytes()
    return QImage(data, width, height, width * 4, QImage.Format.Format_RGBA8888).copy()


def greyscale(image: QImage) -> np.ndarray:
    """The image's brightness, for finding a disc in it."""
    rgba = _pixels(image).astype(np.float32)
    return rgba[..., :3] @ np.array([0.299, 0.587, 0.114], dtype=np.float32)


def paint_label(
    painter: QPainter,
    centre: QPointF,
    scale: float,
    image: QImage | None,
    design: LabelDesign,
) -> None:
    """Paint the printable ring of a label: background, image and text.

    `scale` is device pixels per millimetre; `image` already carries the
    design's colour adjustments.
    """
    ring = _ring(centre, scale, design.media.outer, design.media.inner)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.setClipPath(ring, Qt.ClipOperation.IntersectClip)
    painter.fillPath(ring, QColor(design.background))

    if image is not None and not image.isNull():
        width, height = image.width(), image.height()
        source = design.source
        if source is None:
            x, y, reference = width / 2, height / 2, min(width, height)
        else:
            x, y = source.x * width, source.y * height
            reference = 2 * source.radius * width
        painter.save()
        painter.translate(centre + QPointF(*design.pan) * scale)
        painter.rotate(design.rotation)
        factor = scale * design.image_span / reference
        painter.scale(factor, factor)
        painter.drawImage(QPointF(-x, -y), image)
        painter.restore()

    if design.text:
        _arc_text(painter, centre, scale, design)
    painter.restore()


def paint_disc(painter: QPainter, centre: QPointF, scale: float) -> None:
    """Paint a blank disc, as the preview shows what the print lies on."""
    radius = DISC_DIAMETER / 2 * scale
    surface = QRadialGradient(centre, radius)
    surface.setColorAt(0.0, QColor("#d9dce1"))
    surface.setColorAt(0.97, QColor("#c4c8ce"))
    surface.setColorAt(1.0, QColor("#8d939b"))
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(surface)
    painter.drawEllipse(centre, radius, radius)
    painter.restore()


def paint_hole(
    painter: QPainter,
    centre: QPointF,
    scale: float,
    colour: QColor,
    diameter: float = HOLE_DIAMETER,
) -> None:
    radius = diameter / 2 * scale
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#8d939b"), 1))
    painter.setBrush(colour)
    painter.drawEllipse(centre, radius, radius)
    painter.restore()


def paint_guides(
    painter: QPainter, centre: QPointF, scale: float, design: LabelDesign
) -> None:
    """Dashed circles at the printable ring's edges."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#ffcc66"), 1.5, Qt.PenStyle.DashLine))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for diameter in (design.media.outer, design.media.inner):
        radius = diameter / 2 * scale
        painter.drawEllipse(centre, radius, radius)
    painter.restore()


def paint_alignment_target(
    painter: QPainter, centre: QPointF, scale: float, diameter: float
) -> None:
    """A test print: a cross with millimetre marks at the label's centre.

    Laid on the disc or sheet, it shows how far the print lands from where
    it should.
    """
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#000000"))
    pen.setWidthF(max(1.0, 0.2 * scale))
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    radius = diameter / 2 * scale
    painter.drawEllipse(centre, radius, radius)
    painter.drawEllipse(centre, HOLE_DIAMETER / 2 * scale, HOLE_DIAMETER / 2 * scale)
    painter.drawLine(centre - QPointF(radius, 0), centre + QPointF(radius, 0))
    painter.drawLine(centre - QPointF(0, radius), centre + QPointF(0, radius))
    for mm in range(-20, 21):
        if not mm:
            continue
        length = (2.0 if mm % 5 else 4.0) * scale
        x = centre.x() + mm * scale
        y = centre.y() + mm * scale
        painter.drawLine(
            QPointF(x, centre.y() - length), QPointF(x, centre.y() + length)
        )
        painter.drawLine(
            QPointF(centre.x() - length, y), QPointF(centre.x() + length, y)
        )
    font = QFont("Sans Serif")
    font.setPixelSize(max(6, round(3 * scale)))
    painter.setFont(font)
    for mm in (-20, -10, 10, 20):
        painter.drawText(
            QPointF(centre.x() + mm * scale - 2 * scale, centre.y() - 6 * scale),
            f"{mm:+d}",
        )
    painter.restore()


def print_label(
    printer: QPrinter,
    image: QImage | None,
    design: LabelDesign,
    *,
    sheet: SheetLayout | None,
    slot: int,
    alignment: Alignment,
    test: bool = False,
) -> None:
    """Print a label, or the alignment test print, at its place on the page.

    Without a sheet the disc lies at the centre of the page the printer's
    disc tray offers; on a sheet the label goes on the chosen slot.
    """
    printer.setFullPage(True)
    painter = QPainter()
    if not painter.begin(printer):
        raise OSError("The printer could not be started")
    try:
        scale = printer.resolution() / MM_PER_INCH
        if sheet is None:
            paper = printer.paperRect(QPrinter.Unit.DevicePixel)
            centre = QPointF(paper.width() / 2, paper.height() / 2)
        else:
            x, y = sheet.centres[slot]
            centre = QPointF(x, y) * scale
        centre += QPointF(alignment.x, alignment.y) * scale
        if test:
            paint_alignment_target(painter, centre, scale, design.media.outer)
        else:
            paint_label(painter, centre, scale, image, design)
    finally:
        painter.end()


def export_label(path: Path, image: QImage | None, design: LabelDesign) -> None:
    """Save the label as a PNG or PDF the size of a disc, at print resolution."""
    if path.suffix.lower() == ".pdf":
        writer = QPdfWriter(str(path))
        writer.setResolution(EXPORT_DPI)
        writer.setPageSize(
            QPageSize(QSizeF(DISC_DIAMETER, DISC_DIAMETER), QPageSize.Unit.Millimeter)
        )
        writer.setPageOrientation(QPageLayout.Orientation.Portrait)
        writer.setPageMargins(QMarginsF(0, 0, 0, 0))
        painter = QPainter(writer)
        try:
            scale = writer.resolution() / MM_PER_INCH
            middle = DISC_DIAMETER / 2 * scale
            paint_label(painter, QPointF(middle, middle), scale, image, design)
        finally:
            painter.end()
        return

    side = round(DISC_DIAMETER / MM_PER_INCH * EXPORT_DPI)
    output = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    output.fill(Qt.GlobalColor.transparent)
    dots_per_metre = round(EXPORT_DPI / MM_PER_INCH * 1000)
    output.setDotsPerMeterX(dots_per_metre)
    output.setDotsPerMeterY(dots_per_metre)
    painter = QPainter(output)
    try:
        paint_label(
            painter, QPointF(side / 2, side / 2), side / DISC_DIAMETER, image, design
        )
    finally:
        painter.end()
    if not output.save(str(path.with_suffix(".png"))):
        raise OSError(f"Could not save {path.name}")


def _ring(centre: QPointF, scale: float, outer: float, inner: float) -> QPainterPath:
    ring = QPainterPath()
    ring.addEllipse(centre, outer / 2 * scale, outer / 2 * scale)
    hole = QPainterPath()
    hole.addEllipse(centre, inner / 2 * scale, inner / 2 * scale)
    return ring.subtracted(hole)


def _arc_text(
    painter: QPainter, centre: QPointF, scale: float, design: LabelDesign
) -> None:
    """Set the text round the top of the disc, inside its printable edge."""
    font = QFont(design.font_family)
    font.setWeight(QFont.Weight.DemiBold)
    font.setPixelSize(max(1, round(design.font_size * scale)))
    painter.setFont(font)
    painter.setPen(QColor(design.text_colour))
    metrics = painter.fontMetrics()

    radius = (design.media.outer / 2 - design.font_size * 1.1) * scale
    widths = [metrics.horizontalAdvance(char) for char in design.text]
    angle = -math.pi / 2 - sum(widths) / radius / 2
    for char, width in zip(design.text, widths, strict=True):
        middle = angle + width / radius / 2
        painter.save()
        painter.translate(
            centre.x() + radius * math.cos(middle),
            centre.y() + radius * math.sin(middle),
        )
        painter.rotate(math.degrees(middle) + 90)
        painter.drawText(QPointF(-width / 2, 0), char)
        painter.restore()
        angle += width / radius


def _pixels(image: QImage) -> np.ndarray:
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    width, height = rgba.width(), rgba.height()
    rows = np.frombuffer(rgba.constBits(), np.uint8).reshape(
        height, rgba.bytesPerLine()
    )
    return rows[:, : width * 4].reshape(height, width, 4).copy()
