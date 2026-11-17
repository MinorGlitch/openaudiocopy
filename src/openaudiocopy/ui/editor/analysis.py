"""Prepare bounded display strips in a worker, independent of Qt drawing."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from queue import Empty, Full, Queue

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.editor.audio import AudioSnapshot
from openaudiocopy.core.spectral import (
    FrequencyScale,
    PeakEnvelope,
    PeakStrip,
    SpectralImage,
    SpectralSettings,
    iter_overview,
    iter_peaks,
    rasterize,
)


@dataclass(frozen=True)
class ViewRequest:
    audio: AudioSnapshot
    first: int
    end: int
    settings: SpectralSettings
    frequency: FrequencyScale

    @property
    def key(self) -> tuple[str, int, int, SpectralSettings, FrequencyScale]:
        return (
            self.audio.identifier,
            self.first,
            self.end,
            self.settings,
            self.frequency,
        )


@dataclass(frozen=True)
class ViewData:
    request: ViewRequest
    peaks: PeakEnvelope
    image: SpectralImage
    columns: tuple[tuple[float, float], ...]
    averaged: bool


@dataclass(frozen=True)
class ViewStrip:
    request: ViewRequest
    peaks: PeakStrip | None = None
    image: SpectralImage | None = None
    columns: tuple[tuple[float, float], ...] = ()
    averaged: bool = False


class DisplayStream:
    """Backpressure bounds pending pixels without queuing a Qt event per strip."""

    def __init__(self) -> None:
        self._queue: Queue[ViewStrip] = Queue(maxsize=8)

    def publish(self, strip: ViewStrip, cancel: CancellationToken) -> None:
        while True:
            cancel.check()
            try:
                self._queue.put(strip, timeout=0.025)
                return
            except Full:
                continue

    def take(self) -> ViewStrip | None:
        try:
            return self._queue.get_nowait()
        except Empty:
            return None


def analyze_view(
    request: ViewRequest,
    cancel: CancellationToken,
    publish: Callable[[ViewStrip], None] | None = None,
) -> ViewData:
    left: list[tuple[int, int]] = []
    right: list[tuple[int, int]] = []
    frames = request.end - request.first
    for peaks in iter_peaks(request.audio, request.first, frames, 1024, cancel):
        left.extend(peaks.left)
        right.extend(peaks.right)
        if publish is not None:
            publish(ViewStrip(request=request, peaks=peaks))

    columns: list[tuple[float, float]] = []
    pixels = bytearray()
    last_image: SpectralImage | None = None
    width = 0
    averaged = False
    for spectrum in iter_overview(
        request.audio, request.settings, request.first, frames, 1024, cancel
    ):
        image = rasterize(
            spectrum, 220, frequency_scale=request.frequency, cancel=cancel
        )
        if not pixels:
            width = spectrum.total_display_columns
            pixels = bytearray(width * 3 * image.height)
        for row in range(image.height):
            target = (row * width + spectrum.first_display_column) * 3
            source = row * image.stride
            pixels[target : target + image.stride] = image.rgb[
                source : source + image.stride
            ]
        columns.extend(spectrum.frame_ranges)
        averaged = spectrum.averaged
        last_image = image
        if publish is not None:
            publish(
                ViewStrip(
                    request=request,
                    image=image,
                    columns=spectrum.frame_ranges,
                    averaged=averaged,
                )
            )

    cancel.check()
    assert last_image is not None
    return ViewData(
        request=request,
        peaks=PeakEnvelope(
            first_frame=request.first,
            frames=frames,
            columns=len(left),
            left=tuple(left),
            right=tuple(right),
        ),
        image=replace(last_image, width=width, stride=width * 3, rgb=bytes(pixels)),
        columns=tuple(columns),
        averaged=averaged,
    )
