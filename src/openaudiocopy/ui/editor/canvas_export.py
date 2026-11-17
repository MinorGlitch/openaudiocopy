"""Render an immutable plot for image export without accessing widgets."""

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QByteArray
from PySide6.QtGui import QFont, QImage, QImageWriter, QPainter

from openaudiocopy.core.control import CancellationToken

from . import canvas_layers
from .analysis import ViewData
from .canvas_layers import CanvasGeometry
from .canvas_marks import CanvasMark, render_marks


@dataclass(frozen=True)
class CanvasExport:
    data: ViewData
    first: int
    end: int
    selection: tuple[int, int]
    playhead: int | None
    font: QFont
    marks: tuple[CanvasMark, ...] = ()
    mode: str = "Spectrogram"
    channels: int = 3


def render_image(snapshot: CanvasExport, cancel: CancellationToken) -> QImage:
    cancel.check()
    if snapshot.mode not in ("Waveform", "Spectrogram", "Both"):
        raise ValueError("Unknown audio display mode")

    if snapshot.channels not in (1, 2, 3):
        raise ValueError("Display left, right or both audio channels")
    geometry = CanvasGeometry(
        1200, 720, snapshot.first, snapshot.end, snapshot.mode, snapshot.channels
    )
    image = canvas_layers.background(geometry, 1.0)
    painter = QPainter(image)
    try:
        if snapshot.mode != "Spectrogram":
            canvas_layers.paint_peaks(painter, geometry, snapshot.data.peaks, cancel)
        if snapshot.mode != "Waveform":
            pixels = canvas_layers.spectral_pixels(snapshot.data.image)
            canvas_layers.paint_spectrum(
                painter, geometry, pixels, snapshot.data.columns, cancel
            )
        markers = render_marks(geometry, snapshot.marks, snapshot.font, 1.0)
        painter.drawImage(0, 0, markers.image)
        canvas_layers.overlays(painter, geometry, snapshot.selection, snapshot.playhead)
        labels = canvas_layers.axes(
            geometry,
            snapshot.data.request,
            snapshot.data.averaged,
            snapshot.font,
            1.0,
        )
        painter.drawImage(0, 0, labels)
    finally:
        painter.end()
    cancel.check()
    return image


def write_export(snapshot: CanvasExport, path: Path, cancel: CancellationToken) -> None:
    image = render_image(snapshot, cancel)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".oac-spectrum-", suffix=".png", dir=path.parent
    )
    os.close(descriptor)
    staging = Path(temporary)
    try:
        writer = QImageWriter(str(staging), QByteArray(b"png"))
        if not writer.write(image):
            raise OSError(
                "Could not save the spectrogram image: " + writer.errorString()
            )
        cancel.check()
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)
