"""Lightweight stereo peak meters; no audio reads or canvas redraws."""

import math
import time

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

FLOOR_DB = -60.0


class LevelMeter(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(88, 152)
        self.setAccessibleName("Left and right playback levels in dBFS")
        self.setToolTip("Output peak levels · click to clear peak holds and clipping")
        self.levels = [FLOOR_DB, FLOOR_DB]
        self.peaks = [FLOOR_DB, FLOOR_DB]
        self.clipped = [False, False]
        self.clip_threshold = 32767 / 32768
        self._hold_until = [0.0, 0.0]
        self._updated = time.monotonic()

    @property
    def settled(self) -> bool:
        return all(level <= FLOOR_DB for level in (*self.levels, *self.peaks))

    def advance(self, levels: tuple[float, float], now: float | None = None) -> None:
        if now is None:
            now = time.monotonic()
        elapsed = max(0.0, now - self._updated)
        self._updated = now
        previous = (*self.levels, *self.peaks, *self.clipped)
        for channel, amplitude in enumerate(levels):
            decibels = (
                max(FLOOR_DB, 20 * math.log10(amplitude)) if amplitude > 0 else FLOOR_DB
            )
            self.levels[channel] = max(decibels, self.levels[channel] - 24 * elapsed)
            if decibels >= self.peaks[channel] and amplitude > 0:
                self.peaks[channel] = decibels
                self._hold_until[channel] = now + 1.0
            elif now > self._hold_until[channel]:
                self.peaks[channel] = max(FLOOR_DB, self.peaks[channel] - 18 * elapsed)
            self.clipped[channel] |= amplitude >= self.clip_threshold
        if previous != (*self.levels, *self.peaks, *self.clipped):
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.peaks = list(self.levels)
            self.clipped = [False, False]
            self._hold_until = [0.0, 0.0]
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().text().color())
        font = painter.font()
        font.setPointSizeF(max(8, font.pointSizeF() - 2))
        painter.setFont(font)
        top, height, width = 36.0, 92.0, 14.0
        for decibels in (-60, -48, -36, -24, -12, 0):
            y = top + height * decibels / FLOOR_DB
            painter.drawText(
                QRectF(48, y - 7, 29, 14),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                str(decibels),
            )
        painter.drawText(QRectF(47, 132, 36, 20), Qt.AlignmentFlag.AlignRight, "dBFS")
        for channel, label in enumerate(("L", "R")):
            x = 4.0 + 22 * channel
            painter.setPen(self.palette().text().color())
            painter.drawText(
                QRectF(x, 132, width, 20), Qt.AlignmentFlag.AlignCenter, label
            )
            painter.fillRect(QRectF(x, top, width, height), QColor("#202624"))
            for low, high, color in (
                (-60, -12, "#519e80"),
                (-12, -3, "#d8b24e"),
                (-3, 0, "#d56a59"),
            ):
                limit = min(high, self.levels[channel])
                if limit > low:
                    y = top + height * limit / FLOOR_DB
                    bottom = top + height * low / FLOOR_DB
                    painter.fillRect(QRectF(x, y, width, bottom - y), QColor(color))
            if self.peaks[channel] > FLOOR_DB:
                y = top + height * self.peaks[channel] / FLOOR_DB
                painter.setPen(QPen(QColor("#e6e9e7"), 1.5))
                painter.drawLine(round(x), round(y), round(x + width), round(y))
            color = "#e75248" if self.clipped[channel] else "#3d4541"
            painter.fillRect(QRectF(x, 22, width, 6), QColor(color))
        painter.end()
