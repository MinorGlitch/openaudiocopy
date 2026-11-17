"""Bounded, cancellable analysis; tile boundaries never become audio boundaries."""

from collections.abc import Iterator

from openaudiocopy_kernels import SpectralPower, pcm_minmax, pcm_spectra

from openaudiocopy.core.control import CancellationToken

from .coordinates import OverviewLayout, peak_frame_range
from .model import (
    AudioSamples,
    PeakEnvelope,
    PeakStrip,
    Progress,
    SpectralOverview,
    SpectralSettings,
    SpectralStrip,
    SpectralTile,
)

MAX_READ_FRAMES = 65_536
MAX_TILE_COLUMNS = 256


def _read(
    source: AudioSamples, first: int, frames: int, cancel: CancellationToken
) -> bytes:
    cancel.check()
    pcm = source.read(first, frames, cancel)
    if len(pcm) != frames * 4:
        raise ValueError("Audio source returned an incomplete stereo PCM block")
    cancel.check()
    return pcm


def _window_pcm(
    source: AudioSamples,
    settings: SpectralSettings,
    first_column: int,
    columns: int,
    cancel: CancellationToken,
) -> bytes:
    first = first_column * settings.hop_frames - settings.window_frames // 2
    end = first + settings.window_frames + (columns - 1) * settings.hop_frames
    read_first = max(0, first)
    read_end = min(source.frames, end)
    before = bytes((read_first - first) * 4)
    after = bytes((end - read_end) * 4)
    return before + _read(source, read_first, read_end - read_first, cancel) + after


def _batch_columns(settings: SpectralSettings) -> int:
    # Bound both source IO and the period between cancellation checks.
    read_limit = (MAX_READ_FRAMES - settings.window_frames) // settings.hop_frames + 1
    return min(32, read_limit)


def analyze_tile(
    source: AudioSamples,
    settings: SpectralSettings,
    first_column: int,
    columns: int,
    cancel: CancellationToken,
) -> SpectralTile:
    total_columns = settings.column_count(source.frames)
    if first_column < 0 or not 1 <= columns <= MAX_TILE_COLUMNS:
        raise ValueError("Invalid spectral tile interval")
    if first_column + columns > total_columns:
        raise ValueError("Spectral tile extends beyond the document")

    channels = [bytearray(), bytearray()]
    batch_columns = _batch_columns(settings)
    for offset in range(0, columns, batch_columns):
        count = min(batch_columns, columns - offset)
        pcm = _window_pcm(source, settings, first_column + offset, count, cancel)
        batch = pcm_spectra(pcm, settings.window_frames, settings.hop_frames, count)
        cancel.check()
        for channel in (0, 1):
            channels[channel].extend(batch[channel])

    return SpectralTile(
        settings=settings,
        first_column=first_column,
        columns=columns,
        channels=(bytes(channels[0]), bytes(channels[1])),
    )


def _interval(source: AudioSamples, first: int, frames: int, columns: int) -> None:
    if first < 0 or frames < 1 or first + frames > source.frames:
        raise ValueError("Analysis interval is outside the document")
    if not 1 <= columns <= 2048:
        raise ValueError("Analysis requires 1 to 2048 display columns")


def _overview_layout(
    source: AudioSamples,
    settings: SpectralSettings,
    first_frame: int,
    frames: int,
    columns: int,
) -> OverviewLayout:
    _interval(source, first_frame, frames, columns)
    hop = settings.hop_frames
    total_columns = settings.column_count(source.frames)
    # A column occupies the time cell halfway to its neighbouring centers.
    # Include cells intersecting the viewport, even if their center is just
    # outside it. The final available cell also covers the document's tail.
    first_column = min(total_columns - 1, (2 * first_frame + hop) // (2 * hop))
    end_column = min(
        total_columns,
        (2 * (first_frame + frames) + hop + 2 * hop - 1) // (2 * hop),
    )
    window_columns = end_column - first_column
    return OverviewLayout(
        first_frame=first_frame,
        frames=frames,
        first_column=first_column,
        window_columns=window_columns,
        columns=min(columns, window_columns),
        hop_frames=hop,
    )


def _validate_strip_columns(columns: int) -> None:
    if type(columns) is not int or not 1 <= columns <= 256:
        raise ValueError("Analysis strips must contain 1 to 256 display columns")


def iter_overview(
    source: AudioSamples,
    settings: SpectralSettings,
    first_frame: int,
    frames: int,
    columns: int,
    cancel: CancellationToken,
    *,
    strip_columns: int = 32,
    progress: Progress | None = None,
) -> Iterator[SpectralStrip]:
    """Yield consecutive completed strips, preserving one full-view window grid."""
    _validate_strip_columns(strip_columns)
    layout = _overview_layout(source, settings, first_frame, frames, columns)
    return _iter_overview(source, settings, layout, cancel, strip_columns, progress)


def _average_column(
    source: AudioSamples,
    settings: SpectralSettings,
    layout: OverviewLayout,
    column: int,
    cancel: CancellationToken,
    progress: Progress | None,
) -> tuple[bytes, bytes]:
    start, end = layout.window_range(column)
    batch_columns = _batch_columns(settings)
    average = SpectralPower(settings.window_frames)
    for batch_first in range(start, end, batch_columns):
        count = min(batch_columns, end - batch_first)
        pcm = _window_pcm(source, settings, batch_first, count, cancel)
        average.add(pcm, settings.hop_frames, count)
        cancel.check()
        if progress is not None:
            completed = min(
                layout.frames,
                (batch_first + count) * settings.hop_frames - layout.first_frame,
            )
            progress(completed, layout.frames)

    cancel.check()
    return average.finish()


def _iter_overview(
    source: AudioSamples,
    settings: SpectralSettings,
    layout: OverviewLayout,
    cancel: CancellationToken,
    strip_columns: int,
    progress: Progress | None,
) -> Iterator[SpectralStrip]:
    for first in range(0, layout.columns, strip_columns):
        channels = [bytearray(), bytearray()]
        end = min(layout.columns, first + strip_columns)
        for column in range(first, end):
            cancel.check()
            values = _average_column(source, settings, layout, column, cancel, progress)
            for channel in (0, 1):
                channels[channel].extend(values[channel])

        cancel.check()
        yield SpectralStrip(
            settings=settings,
            first_display_column=first,
            total_display_columns=layout.columns,
            columns=end - first,
            channels=(bytes(channels[0]), bytes(channels[1])),
            frame_ranges=tuple(
                layout.frame_range(column) for column in range(first, end)
            ),
            averaged=layout.window_columns > layout.columns,
        )
        cancel.check()


def analyze_overview(
    source: AudioSamples,
    settings: SpectralSettings,
    first_frame: int,
    frames: int,
    columns: int,
    cancel: CancellationToken,
    progress: Progress | None = None,
) -> SpectralOverview:
    layout = _overview_layout(source, settings, first_frame, frames, columns)
    channels = [bytearray(), bytearray()]
    for strip in _iter_overview(source, settings, layout, cancel, 32, progress):
        for channel in (0, 1):
            channels[channel].extend(strip.channels[channel])

    cancel.check()
    return SpectralOverview(
        settings=settings,
        first_frame=first_frame,
        frames=frames,
        first_column=layout.first_column,
        window_columns=layout.window_columns,
        columns=layout.columns,
        channels=(bytes(channels[0]), bytes(channels[1])),
    )


def iter_peaks(
    source: AudioSamples,
    first_frame: int,
    frames: int,
    columns: int,
    cancel: CancellationToken,
    *,
    strip_columns: int = 32,
    progress: Progress | None = None,
) -> Iterator[PeakStrip]:
    """Yield exact min/max strips without retaining the entire waveform view."""
    _validate_strip_columns(strip_columns)
    _interval(source, first_frame, frames, columns)
    columns = min(columns, frames)
    return _iter_peaks(
        source, first_frame, frames, columns, cancel, strip_columns, progress
    )


def _iter_peaks(
    source: AudioSamples,
    first_frame: int,
    frames: int,
    columns: int,
    cancel: CancellationToken,
    strip_columns: int,
    progress: Progress | None,
) -> Iterator[PeakStrip]:
    for first_column in range(0, columns, strip_columns):
        left: list[tuple[int, int]] = []
        right: list[tuple[int, int]] = []
        end_column = min(columns, first_column + strip_columns)
        for column in range(first_column, end_column):
            start, end = peak_frame_range(first_frame, frames, columns, column)
            low_left = low_right = 32767
            high_left = high_right = -32768
            for first in range(start, end, MAX_READ_FRAMES):
                count = min(MAX_READ_FRAMES, end - first)
                pcm = _read(source, first, count, cancel)
                low_l, high_l, low_r, high_r = pcm_minmax(pcm)
                low_left = min(low_left, low_l)
                high_left = max(high_left, high_l)
                low_right = min(low_right, low_r)
                high_right = max(high_right, high_r)
                cancel.check()
                if progress is not None:
                    progress(first + count - first_frame, frames)

            left.append((low_left, high_left))
            right.append((low_right, high_right))

        cancel.check()
        yield PeakStrip(
            first_frame=first_frame,
            frames=frames,
            total_columns=columns,
            first_column=first_column,
            columns=end_column - first_column,
            left=tuple(left),
            right=tuple(right),
        )
        cancel.check()


def analyze_peaks(
    source: AudioSamples,
    first_frame: int,
    frames: int,
    columns: int,
    cancel: CancellationToken,
    progress: Progress | None = None,
) -> PeakEnvelope:
    left: list[tuple[int, int]] = []
    right: list[tuple[int, int]] = []
    for strip in iter_peaks(
        source, first_frame, frames, columns, cancel, progress=progress
    ):
        left.extend(strip.left)
        right.extend(strip.right)

    cancel.check()
    return PeakEnvelope(
        first_frame=first_frame,
        frames=frames,
        columns=len(left),
        left=tuple(left),
        right=tuple(right),
    )
