"""Cancellable display analysis with a small per-window cache."""

import math
from collections import OrderedDict
from typing import cast

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QScrollBar,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.spectral import BALANCED, FREQUENCY, TRANSIENT, FrequencyScale
from openaudiocopy.ui.task_runner import TaskResult, TaskRunner

from .analysis import DisplayStream, ViewData, ViewRequest, analyze_view
from .buttons import tool_button
from .canvas import AudioCanvas


class AudioView(QWidget):
    selected = Signal(int, int)
    navigated = Signal()
    range_changed = Signal(int, int)
    settled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.audio: AudioSnapshot | None = None
        self.runner = TaskRunner(self)
        self._pending: ViewRequest | None = None
        self._wanted: ViewRequest | None = None
        self._running: ViewRequest | None = None
        self._closing = False
        self._cache: OrderedDict[tuple, ViewData] = OrderedDict()
        self._stream: DisplayStream | None = None
        self._updates = QTimer(self)
        self._updates.setInterval(16)
        self._updates.timeout.connect(self._draw_strips)
        self.canvas = AudioCanvas()
        self.mode = QComboBox()
        self.mode.addItem("Waveform + spectrogram", "Both")
        self.mode.addItem("Waveform", "Waveform")
        self.mode.addItem("Spectrogram", "Spectrogram")
        self.mode.setAccessibleName("Audio view")
        self.channels = QComboBox()
        for label, channels in (("Stereo", 3), ("Left", 1), ("Right", 2)):
            self.channels.addItem(label, channels)
        self.channels.setAccessibleName("Visible channels")
        self.channels.setToolTip("Channels shown in the canvas")
        self.detail = QComboBox()
        self.detail.addItems(("Transient detail", "Balanced", "Frequency detail"))
        self.detail.setCurrentIndex(1)
        self.frequency = QComboBox()
        for label, scale in (
            ("Linear frequency", "linear"),
            ("Log frequency", "log"),
            ("Mel frequency", "mel"),
        ):
            self.frequency.addItem(label, scale)
        self.frequency.setAccessibleName("Frequency scale")
        self.status = QLabel()
        self.scrollbar = QScrollBar(Qt.Orientation.Horizontal)
        self.zoom_in = tool_button("zoom-in", "Zoom in")
        self.zoom_out = tool_button("zoom-out", "Zoom out")
        self.fit = tool_button("fit-all", "Fit entire audio")
        self.zoom_selection = tool_button("fit-selection", "Fit selection")
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(0, 1000)
        self.zoom_slider.setFixedWidth(120)
        self.zoom_slider.setAccessibleName("Time zoom")
        self.zoom_slider.setToolTip("Time zoom")
        self._zoom_timer = QTimer(self)
        self._zoom_timer.setSingleShot(True)
        self._zoom_timer.setInterval(40)
        self._zoom_timer.timeout.connect(self._slider_zoom)
        self._zoom_value = 0
        self.status.setMaximumWidth(140)

        bar = QHBoxLayout()
        for widget in (self.mode, self.channels, self.detail, self.frequency):
            bar.addWidget(widget)
        bar.addStretch()
        bar.addWidget(self.status)
        for widget in (
            self.zoom_out,
            self.zoom_slider,
            self.zoom_in,
            self.fit,
            self.zoom_selection,
        ):
            bar.addWidget(widget)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(bar)
        layout.addWidget(self.canvas, 1)
        layout.addWidget(self.scrollbar)

        self.runner.completed.connect(self._finished)
        self.canvas.selected.connect(self._select_from_canvas)
        self.canvas.zoomed.connect(self.zoom)
        self.canvas.panned.connect(self.pan_by)
        self.mode.currentIndexChanged.connect(self._mode_selected)
        self.channels.currentIndexChanged.connect(self._channels_selected)
        self.zoom_slider.valueChanged.connect(self._queue_zoom)
        self.detail.currentIndexChanged.connect(self.request)
        self.frequency.currentIndexChanged.connect(self.request)
        self.zoom_in.clicked.connect(lambda: self.zoom(0.5))
        self.zoom_out.clicked.connect(lambda: self.zoom(2.0))
        self.fit.clicked.connect(self.show_all)
        self.zoom_selection.clicked.connect(self.show_selection)
        self.scrollbar.valueChanged.connect(self.pan)

    @property
    def busy(self) -> bool:
        return self.runner.busy

    def set_audio(self, audio: AudioSnapshot, *, reset: bool = False) -> None:
        self.audio = audio
        if reset:
            self._cache.clear()
            self.canvas.set_data(None)
            self.set_range(0, audio.frames, user=False)
        else:
            self.set_range(self.canvas.first, self.canvas.end, user=False)

    def set_range(self, first: int, end: int, *, user: bool = True) -> None:
        if self.audio is None:
            return
        if user:
            self.navigated.emit()
        count = min(self.audio.frames, max(1, end - first))
        first = max(0, min(first, self.audio.frames - count))
        self.canvas.first = first
        self.canvas.end = first + count
        self.scrollbar.blockSignals(True)
        self.scrollbar.setRange(0, max(0, self.audio.frames - count))
        self.scrollbar.setPageStep(count)
        self.scrollbar.setValue(first)
        self.scrollbar.blockSignals(False)
        if self.audio.frames > 1:
            value = round(
                1000
                * math.log2(self.audio.frames / count)
                / math.log2(self.audio.frames)
            )
        else:
            value = 0
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(value)
        self.zoom_slider.blockSignals(False)
        self.request()
        self.range_changed.emit(first, first + count)

    def show_all(self) -> None:
        if self.audio:
            self.set_range(0, self.audio.frames)

    def show_selection(self) -> None:
        start, end = self.canvas.selection
        if end > start:
            self.set_range(start, end)

    def zoom(self, factor: float, center: int | None = None) -> None:
        first, end = self.canvas.first, self.canvas.end
        if center is None:
            center = (first + end) // 2
        count = max(1, round((end - first) * factor))
        fraction = (center - first) / max(1, end - first)
        start = round(center - fraction * count)
        self.set_range(start, start + count)

    def pan(self, start: int) -> None:
        self.set_range(start, start + self.canvas.end - self.canvas.first)

    def _queue_zoom(self, value: int) -> None:
        self._zoom_value = value
        if not self._zoom_timer.isActive():
            self._zoom_timer.start()

    def _slider_zoom(self) -> None:
        if self.audio is None or not self.audio.frames:
            return
        count = max(1, round(self.audio.frames ** (1 - self._zoom_value / 1000)))
        self.zoom(count / max(1, self.canvas.end - self.canvas.first))

    def pan_by(self, fraction: float) -> None:
        count = self.canvas.end - self.canvas.first
        first = self.canvas.first + round(fraction * count)
        self.set_range(first, first + count)

    def _mode_selected(self) -> None:
        self.set_mode(str(self.mode.currentData()))

    def _channels_selected(self) -> None:
        self.canvas.channels = int(self.channels.currentData())

    def set_mode(self, mode: str) -> None:
        self.canvas.mode = mode
        self.detail.setEnabled(mode != "Waveform")
        self.frequency.setEnabled(mode != "Waveform")

    def _select_from_canvas(self, start: int, end: int) -> None:
        self.navigated.emit()
        self.selected.emit(start, end)

    def select(self, start: int, end: int) -> None:
        self.canvas.selection = (start, end)
        self.canvas.update()

    def request(self) -> None:
        if self.audio is None or self._closing:
            return
        if not self.audio.frames:
            self._pending = self._wanted = None
            self.runner.cancel()
            self.canvas.set_data(None)
            self.status.setText("Empty audio")
            return
        request = ViewRequest(
            self.audio,
            self.canvas.first,
            self.canvas.end,
            (TRANSIENT, BALANCED, FREQUENCY)[self.detail.currentIndex()],
            cast(FrequencyScale, self.frequency.currentData()),
        )
        if (
            self._wanted is not None
            and self._wanted.key == request.key
            and (
                self.runner.busy
                or (
                    self.canvas.data is not None
                    and self.canvas.data.request.key == request.key
                )
            )
        ):
            return
        self._wanted = request
        cached = self._cache.get(request.key)
        if cached is not None:
            self._pending = None
            self.runner.cancel()
            self._display(cached)
            return
        self._pending = request
        self.canvas.begin_request(request)
        self.status.setText("Rendering…")
        if self.runner.busy:
            self.runner.cancel()
        else:
            self._start()

    def _start(self) -> None:
        request, self._pending = self._pending, None
        if request is not None and not self._closing:
            stream = DisplayStream()
            self._stream = stream
            self._running = request
            self._updates.start()
            self.runner.start(
                lambda cancel: analyze_view(
                    request, cancel, lambda strip: stream.publish(strip, cancel)
                )
            )

    def _draw_strips(self) -> None:
        if self._stream is None:
            return
        # Each tick is bounded, even when the producer finishes a short file at once.
        for _ in range(8):
            strip = self._stream.take()
            if strip is None:
                break
            if (
                not self._closing
                and self._wanted is not None
                and self._wanted.key == strip.request.key
            ):
                self.canvas.add_strip(strip)

    def _finished(self, result: TaskResult) -> None:
        self._updates.stop()
        running, self._running = self._running, None
        self._draw_strips()
        self._stream = None
        if self._closing:
            self._cache.clear()
            self.audio = None
            self.canvas.set_data(None)
            self.settled.emit()
            return
        if isinstance(result.value, ViewData):
            data = result.value
            if self._wanted is not None and self._wanted.key == data.request.key:
                self._cache[data.request.key] = data
                self._cache.move_to_end(data.request.key)
                while len(self._cache) > 4:
                    self._cache.popitem(last=False)
                self.canvas.finish_data(data)
                self._display_status(data)
        elif (
            result.error
            and running is not None
            and self._wanted is not None
            and running.key == self._wanted.key
        ):
            self.status.setText(result.error)
        self._start()
        self.settled.emit()

    def _display(self, data: ViewData) -> None:
        self.canvas.set_data(data)
        self._display_status(data)

    def _display_status(self, data: ViewData) -> None:
        self.status.clear()

    def shutdown(self) -> bool:
        self._closing = True
        self._zoom_timer.stop()
        self._pending = self._wanted = None
        self.runner.cancel()
        if self.runner.busy:
            return False
        self._updates.stop()
        self._stream = None
        self._cache.clear()
        self.audio = None
        self.canvas.set_data(None)
        return True
