"""Cached audio plots with selection and inexpensive playback overlays."""

from pathlib import Path

from PySide6.QtCore import QEvent, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QImage,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QRegion,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from openaudiocopy.core.control import CancellationToken

from . import canvas_layers
from .analysis import ViewData, ViewRequest, ViewStrip
from .canvas_export import CanvasExport, write_export
from .canvas_layers import CanvasGeometry
from .canvas_marks import CanvasMark, MarkDisplay, render_marks


class AudioCanvas(QWidget):
    selected = Signal(int, int)
    zoomed = Signal(float, int)
    panned = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(420, 280)
        self.setMouseTracking(True)
        self.setAccessibleName("Audio waveform and spectrogram")
        self.data: ViewData | None = None
        self.first = 0
        self.end = 1
        self.selection = (0, 0)
        self._playhead: int | None = None
        self._mode = "Both"
        self._channels = 3
        self._anchor: int | None = None
        self._request: ViewRequest | None = None
        self._accepting = False
        self._averaged = False
        self._strips: list[ViewStrip] = []
        self._peak_columns: set[int] = set()
        self._spectral_columns: set[tuple[float, float]] = set()
        self._fallback: tuple[QImage, CanvasGeometry] | None = None
        self._geometry = self._current_geometry()
        self._plots = canvas_layers.background(self._geometry, self.devicePixelRatioF())
        self._axes = QImage()
        self._axes_key: tuple | None = None
        self._marks: tuple[CanvasMark, ...] = ()
        self._mark_display: MarkDisplay | None = None
        self._mark_key: tuple | None = None

    @property
    def mode(self) -> str:
        return self._mode

    @mode.setter
    def mode(self, value: str) -> None:
        if value not in ("Both", "Waveform", "Spectrogram"):
            raise ValueError("Unknown audio display mode")
        if value != self._mode:
            self._mode = value
            self._rebuild()

    @property
    def playhead(self) -> int | None:
        return self._playhead

    @property
    def channels(self) -> int:
        return self._channels

    @channels.setter
    def channels(self, value: int) -> None:
        if value not in (1, 2, 3):
            raise ValueError("Display left, right or both audio channels")
        if value != self._channels:
            self._channels = value
            self._rebuild()

    @playhead.setter
    def playhead(self, frame: int | None) -> None:
        self.set_playhead(frame)

    def set_playhead(self, frame: int | None, *, immediate: bool = False) -> None:
        if frame == self._playhead:
            return
        previous, self._playhead = self._playhead, frame
        changed = QRegion()
        for position in (previous, frame):
            if position is None or not self.first <= position <= self.end:
                continue
            area = self._geometry.area
            dirty = QRectF(
                self._geometry.x(position) - 3, area.top() - 1, 7, area.height() + 2
            )
            rect = dirty.toAlignedRect().intersected(self.rect())
            if immediate:
                changed |= QRegion(rect)
            else:
                self.update(rect)
        if not changed.isEmpty():
            self.repaint(changed)

    def _current_geometry(self) -> CanvasGeometry:
        return CanvasGeometry(
            self.width(),
            self.height(),
            self.first,
            self.end,
            self._mode,
            self._channels,
        )

    def set_marks(self, marks: tuple[CanvasMark, ...]) -> None:
        if len(marks) > 16384:
            raise ValueError("Display at most 16,384 audio markers at once")
        if marks != self._marks:
            self._marks = marks
            self._prepare_marks()
            self.update(self.plot_rect().adjusted(-1, -1, 1, 1).toAlignedRect())

    def begin_request(self, request: ViewRequest) -> None:
        if self._request is not None:
            self._fallback = self._plots.copy(), self._geometry
        self._request = request
        self.first, self.end = request.first, request.end
        self._accepting = True
        self._averaged = False
        self._strips.clear()
        self._peak_columns.clear()
        self._spectral_columns.clear()
        self._rebuild()

    def add_strip(self, strip: ViewStrip) -> None:
        if (
            not self._accepting
            or self._request is None
            or strip.request.key != self._request.key
        ):
            return
        self._strips.append(strip)
        painter = QPainter(self._plots)
        dirty = self._paint_strip(painter, strip)
        painter.end()
        if strip.peaks is not None:
            first = strip.peaks.first_column
            self._peak_columns.update(range(first, first + strip.peaks.columns))
        self._spectral_columns.update(strip.columns)
        if strip.averaged != self._averaged and strip.image is not None:
            self._averaged = strip.averaged
            self._prepare_axes()
            self.update(QRect(0, 0, self.width(), 27))
        if not dirty.isEmpty():
            self.update(dirty.adjusted(-1, -1, 1, 1).toAlignedRect())

    def finish_data(self, data: ViewData) -> None:
        if self._request is not None and data.request.key != self._request.key:
            return
        streamed = (
            self._accepting
            and len(self._peak_columns) == data.peaks.columns
            and len(self._spectral_columns) == data.image.width
        )
        self.data = data
        self._request = data.request
        self._averaged = data.averaged
        self._accepting = False
        self._strips.clear()
        self._peak_columns.clear()
        self._spectral_columns.clear()
        self._fallback = None
        if streamed:
            self._prepare_axes()
        else:
            self._rebuild()

    def set_data(self, data: ViewData | None) -> None:
        self.data = data
        self._request = data.request if data is not None else None
        self._accepting = False
        self._averaged = bool(data and data.averaged)
        self._strips.clear()
        self._peak_columns.clear()
        self._spectral_columns.clear()
        self._fallback = None
        if data is not None:
            self.first, self.end = data.request.first, data.request.end
        else:
            self._marks = ()
        self._rebuild()

    def _paint_strip(self, painter: QPainter, strip: ViewStrip) -> QRectF:
        dirty = QRectF()
        if strip.peaks is not None:
            dirty = canvas_layers.paint_peaks(painter, self._geometry, strip.peaks)
            first = strip.peaks.frame_range(0)[0]
            end = strip.peaks.frame_range(strip.peaks.columns - 1)[1]
            margin = (self.end - self.first) * 2 / self._geometry.area.width()
            for previous in self._strips:
                peaks = previous.peaks
                if peaks is None or previous is strip:
                    continue
                near_first = peaks.frame_range(0)[0]
                near_end = peaks.frame_range(peaks.columns - 1)[1]
                if near_end >= first - margin and near_first <= end + margin:
                    # Neighboring envelopes can share a screen pixel. Restore
                    # their bars after clearing the newly received interval.
                    canvas_layers.paint_peaks(
                        painter, self._geometry, peaks, erase=False
                    )
        if strip.image is not None:
            pixels = canvas_layers.spectral_pixels(strip.image)
            dirty = dirty.united(
                canvas_layers.paint_spectrum(
                    painter, self._geometry, pixels, strip.columns
                )
            )
        return dirty

    def _rebuild(self) -> None:
        self._geometry = self._current_geometry()
        self._plots = canvas_layers.background(self._geometry, self.devicePixelRatioF())
        if self._accepting and self._fallback is not None:
            canvas_layers.reproject(self._plots, self._geometry, *self._fallback)
        painter = QPainter(self._plots)
        if self._accepting:
            for strip in self._strips:
                self._paint_strip(painter, strip)
        elif self.data is not None:
            canvas_layers.paint_peaks(painter, self._geometry, self.data.peaks)
            pixels = canvas_layers.spectral_pixels(self.data.image)
            canvas_layers.paint_spectrum(
                painter, self._geometry, pixels, self.data.columns
            )
        painter.end()
        self._prepare_axes()
        self._prepare_marks()
        self.update()

    def _prepare_marks(self) -> None:
        key = (
            self._geometry,
            self._marks,
            self.font().toString(),
            self.devicePixelRatioF(),
        )
        if key != self._mark_key:
            self._mark_display = render_marks(
                self._geometry, self._marks, self.font(), self.devicePixelRatioF()
            )
            self._mark_key = key

    def _prepare_axes(self) -> None:
        if self._request is None:
            self._axes = QImage()
            self._axes_key = None
            return
        key = (
            self._geometry,
            self._request.settings,
            self._request.frequency,
            self._averaged,
            self.font().toString(),
            self.devicePixelRatioF(),
        )
        if key != self._axes_key:
            self._axes = canvas_layers.axes(
                self._geometry,
                self._request,
                self._averaged,
                self.font(),
                self.devicePixelRatioF(),
            )
            self._axes_key = key

    def plot_rect(self, width: int | None = None, height: int | None = None) -> QRectF:
        return CanvasGeometry(
            width or self.width(),
            height or self.height(),
            self.first,
            self.end,
            self.mode,
            self.channels,
        ).area

    def frame_at(self, x: float) -> int:
        area = self.plot_rect()
        fraction = max(0.0, min(1.0, (x - area.left()) / area.width()))
        return round(self.first + fraction * (self.end - self.first))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._anchor = self.frame_at(event.position().x())
            self.selected.emit(self._anchor, self._anchor)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        frame = self.frame_at(event.position().x())
        text = f"{frame / 44100:.6f} s · sample {frame:,}"
        if self._mark_display is not None:
            marked = self._mark_display.tooltip(
                event.position().x(), event.position().y()
            )
            if marked:
                text += "\n" + marked
        self.setToolTip(text)
        if self._anchor is not None:
            self.selected.emit(min(frame, self._anchor), max(frame, self._anchor))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.mouseMoveEvent(event)
            self._anchor = None

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = (
            event.pixelDelta()
            if not event.pixelDelta().isNull()
            else event.angleDelta()
        )
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier or abs(
            delta.x()
        ) > abs(delta.y()):
            movement = delta.x() or delta.y()
            self.panned.emit(-movement / 600)
        elif delta.y():
            self.zoomed.emit(
                2 ** (-max(-480, min(480, delta.y())) / 480),
                self.frame_at(event.position().x()),
            )
        event.accept()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_plots"):
            self._rebuild()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange and hasattr(
            self, "_plots"
        ):
            self._rebuild()
            return
        if event.type() == QEvent.Type.FontChange and hasattr(self, "_plots"):
            self._prepare_axes()
            self._prepare_marks()
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setClipRegion(event.region())
        painter.drawImage(0, 0, self._plots)
        if self._request is not None:
            if self._mark_display is not None:
                painter.drawImage(0, 0, self._mark_display.image)
            canvas_layers.overlays(
                painter, self._geometry, self.selection, self.playhead
            )
            painter.drawImage(0, 0, self._axes)

    def export_snapshot(self, *, mode: str = "Spectrogram") -> CanvasExport:
        if self.data is None or self._accepting:
            raise ValueError("Wait for the spectrogram to finish")
        return CanvasExport(
            self.data,
            self.first,
            self.end,
            self.selection,
            self.playhead,
            self.font(),
            self._marks,
            mode=mode,
            channels=self.channels,
        )

    def export_image(self, path: Path) -> None:
        write_export(self.export_snapshot(), path, CancellationToken())
