"""Absolute window placement, amplitude and bounded source access."""

import math
import struct
from collections.abc import Callable

import pytest
from openaudiocopy_kernels import pcm_spectra

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.spectral import (
    SpectralSettings,
    analyze_overview,
    analyze_peaks,
    analyze_tile,
)


class Samples:
    def __init__(self, pcm: bytes) -> None:
        self.pcm = pcm
        self.frames = len(pcm) // 4
        self.reads: list[tuple[int, int]] = []

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        assert 0 <= start <= start + count <= self.frames
        self.reads.append((start, count))
        return self.pcm[start * 4 : (start + count) * 4]


def signal(frames: int, value: Callable[[int], tuple[int, int]]) -> Samples:
    return Samples(b"".join(struct.pack("<hh", *value(n)) for n in range(frames)))


def test_separate_channels_amplitude_bin_coordinates_and_db_reference() -> None:
    settings = SpectralSettings(window_frames=1024, hop_frames=256)
    source = signal(
        8192,
        lambda n: (
            round(16384 * math.sin(2 * math.pi * 32 * n / 1024)),
            round(8192 * math.cos(2 * math.pi * 96 * n / 1024)),
        ),
    )
    tile = analyze_tile(source, settings, 4, 8, CancellationToken())
    assert tile.bin_hz == 44100 / 1024
    assert tile.center_frame(0) == 1024
    assert tile.center_frame(7) == 2816
    for column in range(tile.columns):
        assert tile.value(0, column, 32) == pytest.approx(-6.0206, abs=0.001)
        assert tile.value(1, column, 96) == pytest.approx(-12.0412, abs=0.001)
        assert tile.value(0, column, 96) < -90
        assert tile.value(1, column, 32) < -90


def test_dc_and_nyquist_are_not_doubled() -> None:
    source = signal(2048, lambda n: (16384, 8192 * (-1) ** n))
    settings = SpectralSettings(window_frames=256, hop_frames=64)
    tile = analyze_tile(source, settings, 4, 1, CancellationToken())
    assert tile.value(0, 0, 0) == pytest.approx(20 * math.log10(0.5), abs=1e-5)
    assert tile.value(1, 0, 128) == pytest.approx(20 * math.log10(0.25), abs=1e-5)


def test_impulse_matches_analytic_hann_amplitude() -> None:
    source = signal(2048, lambda n: (16384 if n == 512 else 0, 0))
    settings = SpectralSettings(window_frames=256, hop_frames=64)
    tile = analyze_tile(source, settings, 8, 1, CancellationToken())
    assert tile.value(0, 0, 10) == pytest.approx(20 * math.log10(1 / 128), abs=1e-5)
    assert tile.value(0, 0, 0) == pytest.approx(20 * math.log10(0.5 / 128), abs=1e-5)
    assert tile.value(1, 0, 10) == -200.0


def test_tile_edges_and_batch_boundaries_do_not_change_spectra() -> None:
    source = signal(80000, lambda n: ((n * 251) % 60000 - 30000, n % 101 - 50))
    settings = SpectralSettings()
    complete = analyze_tile(source, settings, 0, 157, CancellationToken())
    pieces = [
        analyze_tile(source, settings, first, count, CancellationToken())
        for first, count in ((0, 17), (17, 64), (81, 76))
    ]
    for channel in (0, 1):
        assert (
            b"".join(piece.channels[channel] for piece in pieces)
            == complete.channels[channel]
        )
    assert max(count for _, count in source.reads) <= 65536


def test_zero_padding_only_at_document_edges() -> None:
    source = signal(400, lambda n: (12345, -12345))
    settings = SpectralSettings(window_frames=256, hop_frames=64)
    tile = analyze_tile(source, settings, 0, 7, CancellationToken())
    for column in range(7):
        center = column * 64
        first = center - 128
        expected = bytes(max(0, -first) * 4)
        expected += source.pcm[max(0, first) * 4 : min(400, first + 256) * 4]
        expected += bytes(max(0, first + 256 - 400) * 4)
        result = pcm_spectra(expected, 256, 64, 1)
        for channel in (0, 1):
            width = tile.bins * 4
            assert (
                tile.channels[channel][column * width : (column + 1) * width]
                == result[channel]
            )


def test_overview_averages_power_not_decibels() -> None:
    source = signal(10000, lambda n: (10000 if 3000 <= n < 4000 else 0, 0))
    settings = SpectralSettings(window_frames=256, hop_frames=64)
    count = settings.column_count(source.frames)
    tile = analyze_tile(source, settings, 0, count, CancellationToken())
    progress: list[tuple[int, int]] = []
    overview = analyze_overview(
        source,
        settings,
        0,
        source.frames,
        7,
        CancellationToken(),
        lambda done, total: progress.append((done, total)),
    )
    for column in range(overview.columns):
        first, end = overview.window_range(column)
        powers = [10 ** (tile.value(0, n, 0) / 10) for n in range(first, end)]
        expected = max(-200, 10 * math.log10(sum(powers) / len(powers)))
        assert overview.value(0, column, 0) == pytest.approx(expected, abs=1e-5)
    assert progress[-1] == (source.frames, source.frames)
    assert progress == sorted(progress)


def test_peaks_include_brief_transients_channel_polarity_and_final_partial_bin() -> (
    None
):
    source = signal(
        200003, lambda n: (-32768 if n == 199999 else 3, 32767 if n == 1 else -4)
    )
    peaks = analyze_peaks(source, 0, source.frames, 3, CancellationToken())
    assert peaks.frame_range(0) == (0, 66667)
    assert peaks.frame_range(2) == (133335, 200003)
    assert peaks.left == ((3, 3), (3, 3), (-32768, 3))
    assert peaks.right == ((-4, 32767), (-4, -4), (-4, -4))
    assert max(count for _, count in source.reads) <= 65536


def test_cancellation_between_bounded_batches_and_invalid_source() -> None:
    source = Samples(bytes(200000 * 4))
    token = CancellationToken()

    def stop(done: int, total: int) -> None:
        token.cancel()

    with pytest.raises(JobCancelled):
        analyze_overview(source, SpectralSettings(), 0, source.frames, 1, token, stop)
    assert len(source.reads) == 1

    source.frames += 100000
    with pytest.raises(ValueError, match="incomplete"):
        analyze_peaks(source, source.frames - 20, 20, 1, CancellationToken())


@pytest.mark.parametrize("operation", ["peaks", "overview"])
def test_final_progress_callback_can_cancel(operation: str) -> None:
    source = Samples(bytes(4096))
    cancel = CancellationToken()

    def stop(done: int, total: int) -> None:
        if done == total:
            cancel.cancel()

    with pytest.raises(JobCancelled):
        if operation == "peaks":
            analyze_peaks(source, 0, source.frames, 1, cancel, stop)
        else:
            analyze_overview(
                source, SpectralSettings(), 0, source.frames, 1, cancel, stop
            )


def test_partial_view_has_exact_intersecting_time_cells() -> None:
    source = signal(2000, lambda n: (n, -n))
    settings = SpectralSettings(window_frames=256, hop_frames=64)
    overview = analyze_overview(source, settings, 500, 100, 100, CancellationToken())
    assert overview.columns == 2
    assert overview.window_range(0) == (8, 9)
    assert overview.window_range(1) == (9, 10)
    assert overview.frame_range(0) == (500, 544)
    assert overview.frame_range(1) == (544, 600)
    detailed = analyze_tile(source, settings, 8, 2, CancellationToken())
    assert overview.channels == detailed.channels


def test_last_available_window_covers_short_document_tail() -> None:
    source = Samples(bytes(1400 * 4))
    settings = SpectralSettings()
    overview = analyze_overview(source, settings, 1350, 50, 100, CancellationToken())
    assert overview.columns == 1
    assert overview.window_range(0) == (2, 3)
    assert overview.frame_range(0) == (1350, 1400)
