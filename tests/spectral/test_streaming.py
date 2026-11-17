"""Partial views keep complete-view numbers, coordinates and cancellation."""

import math
import struct
from dataclasses import FrozenInstanceError

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.spectral import (
    FrequencyScale,
    SpectralSettings,
    analyze_overview,
    analyze_peaks,
    iter_overview,
    iter_peaks,
    rasterize,
)


class GeneratedSamples:
    def __init__(self, frames: int) -> None:
        self.frames = frames
        self.reads: list[tuple[int, int]] = []
        self.period = b"".join(
            struct.pack(
                "<hh",
                round(20000 * math.sin(2 * math.pi * 17 * n / 1024)),
                round(10000 * math.cos(2 * math.pi * 55 * n / 1024)),
            )
            for n in range(1024)
        )

    def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        assert 0 <= start <= start + count <= self.frames
        self.reads.append((start, count))
        offset = start % 1024
        repeated = self.period * ((offset + count + 1023) // 1024)
        return repeated[offset * 4 : (offset + count) * 4]


@pytest.mark.parametrize("strip_columns", [1, 7, 32, 256])
@pytest.mark.parametrize("hop", [37, 128])
def test_spectral_strips_are_byte_identical_with_same_reads_and_coordinates(
    strip_columns: int, hop: int
) -> None:
    source = GeneratedSamples(170003)
    settings = SpectralSettings(window_frames=256, hop_frames=hop)
    complete = analyze_overview(source, settings, 713, 168017, 91, CancellationToken())
    complete_reads = tuple(source.reads)
    source.reads.clear()
    strips = tuple(
        iter_overview(
            source,
            settings,
            713,
            168017,
            91,
            CancellationToken(),
            strip_columns=strip_columns,
        )
    )

    for channel in (0, 1):
        assert (
            b"".join(strip.channels[channel] for strip in strips)
            == complete.channels[channel]
        )
    assert tuple(source.reads) == complete_reads
    assert [interval for strip in strips for interval in strip.frame_ranges] == [
        complete.frame_range(column) for column in range(complete.columns)
    ]
    assert all(strip.total_display_columns == 91 and strip.averaged for strip in strips)
    assert [strip.first_display_column for strip in strips] == list(
        range(0, 91, strip_columns)
    )
    assert sum(strip.columns for strip in strips) == 91


@pytest.mark.parametrize("strip_columns", [1, 7, 32, 256])
def test_peak_strips_preserve_minmax_and_global_bin_boundaries(
    strip_columns: int,
) -> None:
    source = GeneratedSamples(300011)
    complete = analyze_peaks(source, 19, 290003, 71, CancellationToken())
    complete_reads = tuple(source.reads)
    source.reads.clear()
    strips = tuple(
        iter_peaks(
            source,
            19,
            290003,
            71,
            CancellationToken(),
            strip_columns=strip_columns,
        )
    )
    assert tuple(pair for strip in strips for pair in strip.left) == complete.left
    assert tuple(pair for strip in strips for pair in strip.right) == complete.right
    assert tuple(source.reads) == complete_reads
    assert [strip.frame_range(c) for strip in strips for c in range(strip.columns)] == [
        complete.frame_range(c) for c in range(complete.columns)
    ]
    assert all(strip.first_frame == 19 and strip.frames == 290003 for strip in strips)
    assert all(strip.total_columns == 71 for strip in strips)
    assert strips[-1].frame_range(strips[-1].columns - 1)[1] == 290022


def test_short_views_and_tail_keep_effective_column_counts() -> None:
    source = GeneratedSamples(1400)
    settings = SpectralSettings(window_frames=256, hop_frames=64)
    strips = tuple(iter_overview(source, settings, 500, 100, 2048, CancellationToken()))
    assert len(strips) == 1
    assert strips[0].total_display_columns == strips[0].columns == 2
    assert strips[0].frame_ranges == ((500, 544), (544, 600))
    assert not strips[0].averaged

    tail = next(
        iter_overview(source, SpectralSettings(), 1350, 50, 100, CancellationToken())
    )
    assert tail.total_display_columns == tail.columns == 1
    assert tail.frame_ranges == ((1350, 1400),)
    peaks = tuple(iter_peaks(source, 1350, 3, 2048, CancellationToken()))
    assert peaks[0].total_columns == peaks[0].columns == 3
    assert peaks[0].frame_range(2) == (1352, 1353)


@pytest.mark.parametrize("spectral", [True, False])
def test_long_album_yields_before_full_scan_and_cancel_reads_nothing_more(
    spectral: bool,
) -> None:
    source = GeneratedSamples(54 * 60 * 44100)
    cancel = CancellationToken()
    progress: list[tuple[int, int]] = []

    def update(done: int, total: int) -> None:
        progress.append((done, total))

    if spectral:
        stream = iter_overview(
            source,
            SpectralSettings(),
            0,
            source.frames,
            1024,
            cancel,
            progress=update,
        )
    else:
        stream = iter_peaks(
            source,
            0,
            source.frames,
            1024,
            cancel,
            progress=update,
        )
    first = next(stream)
    assert first.columns == 32
    assert max(start + count for start, count in source.reads) < source.frames // 10
    assert max(count for _, count in source.reads) <= 65536
    assert 0 < progress[-1][0] < source.frames // 10
    assert progress == sorted(progress)
    reads_before_cancel = len(source.reads)

    cancel.cancel()
    with pytest.raises(JobCancelled):
        next(stream)
    assert len(source.reads) == reads_before_cancel


@pytest.mark.parametrize("spectral", [True, False])
def test_progress_callback_can_cancel_before_first_strip(spectral: bool) -> None:
    source = GeneratedSamples(100000)
    cancel = CancellationToken()

    def stop(done: int, total: int) -> None:
        cancel.cancel()

    if spectral:
        stream = iter_overview(
            source, SpectralSettings(), 0, source.frames, 1, cancel, progress=stop
        )
    else:
        stream = iter_peaks(source, 0, source.frames, 1, cancel, progress=stop)
    with pytest.raises(JobCancelled):
        next(stream)
    assert len(source.reads) == 1


@pytest.mark.parametrize("scale", ("linear", "log", "mel"))
def test_rasterized_strips_join_to_the_complete_image(scale: FrequencyScale) -> None:
    source = GeneratedSamples(17003)
    settings = SpectralSettings(window_frames=256, hop_frames=64)
    complete = analyze_overview(source, settings, 33, 16007, 37, CancellationToken())
    expected = rasterize(complete, 19, frequency_scale=scale)
    combined = bytearray(len(expected.rgb))
    for strip in iter_overview(
        source, settings, 33, 16007, 37, CancellationToken(), strip_columns=7
    ):
        image = rasterize(strip, 19, frequency_scale=scale)
        for row in range(image.height):
            destination = row * expected.stride + strip.first_display_column * 3
            combined[destination : destination + image.stride] = image.rgb[
                row * image.stride : (row + 1) * image.stride
            ]
    assert bytes(combined) == expected.rgb


@pytest.mark.parametrize("strip_columns", [0, -1, 257])
def test_invalid_strip_sizes_fail_without_reading(strip_columns: int) -> None:
    source = GeneratedSamples(1000)
    with pytest.raises(ValueError, match="strips"):
        iter_overview(
            source,
            SpectralSettings(),
            0,
            1000,
            32,
            CancellationToken(),
            strip_columns=strip_columns,
        )
    with pytest.raises(ValueError, match="strips"):
        iter_peaks(
            source, 0, 1000, 32, CancellationToken(), strip_columns=strip_columns
        )
    assert not source.reads


def test_strips_are_immutable_and_reject_negative_local_coordinates() -> None:
    source = GeneratedSamples(1000)
    spectrum = next(
        iter_overview(source, SpectralSettings(), 0, 1000, 32, CancellationToken())
    )
    peaks = next(iter_peaks(source, 0, 1000, 32, CancellationToken()))
    with pytest.raises(FrozenInstanceError):
        spectrum.columns = 10  # type: ignore[read-only]
    with pytest.raises(IndexError):
        spectrum.frame_range(-1)
    with pytest.raises(IndexError):
        peaks.frame_range(-1)
    with pytest.raises(IndexError):
        spectrum.value(2, 0, 0)


def test_hop_must_keep_half_window_overlap() -> None:
    SpectralSettings(window_frames=256, hop_frames=128)
    with pytest.raises(ValueError, match="overlap"):
        SpectralSettings(window_frames=256, hop_frames=129)


def test_source_failure_does_not_invalidate_already_delivered_strip() -> None:
    class FailingSource(GeneratedSamples):
        fail = False

        def read(self, start: int, count: int, cancel: CancellationToken) -> bytes:
            if self.fail:
                raise OSError("Source no longer available")
            return super().read(start, count, cancel)

    source = FailingSource(20000)
    stream = iter_overview(
        source,
        SpectralSettings(),
        0,
        source.frames,
        37,
        CancellationToken(),
        strip_columns=7,
    )
    first = next(stream)
    original = first.channels
    source.fail = True
    with pytest.raises(OSError, match="no longer available"):
        next(stream)
    assert first.channels == original
    assert first.frame_range(0)[0] == 0


@pytest.mark.parametrize("spectral", [True, False])
def test_stream_progress_finishes_at_requested_length(spectral: bool) -> None:
    source = GeneratedSamples(30000)
    progress: list[tuple[int, int]] = []

    def record(done: int, total: int) -> None:
        progress.append((done, total))

    if spectral:
        strips = tuple(
            iter_overview(
                source,
                SpectralSettings(),
                333,
                29000,
                37,
                CancellationToken(),
                strip_columns=7,
                progress=record,
            )
        )
    else:
        strips = tuple(
            iter_peaks(
                source,
                333,
                29000,
                37,
                CancellationToken(),
                strip_columns=7,
                progress=record,
            )
        )
    assert len(strips) > 1
    assert progress[-1] == (29000, 29000)
    assert progress == sorted(progress)
    assert all(0 < done <= total == 29000 for done, total in progress)
