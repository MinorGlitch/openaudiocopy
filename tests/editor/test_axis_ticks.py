"""Readable axis intervals without moving or rounding the displayed audio."""

from itertools import pairwise

import pytest
from PySide6.QtGui import QFont, QFontMetricsF
from PySide6.QtWidgets import QApplication

from openaudiocopy.core.spectral.frequency import FrequencyScale
from openaudiocopy.ui.editor.axis_ticks import frequency_ticks, time_ticks


def measure(label: str) -> float:
    return len(label) * 7.0


def test_time_labels_use_absolute_rounded_intervals_and_clock_notation() -> None:
    first = round(88.577 * 44100)
    end = round(101.218 * 44100)
    ticks = time_ticks(first, end, 800, measure)

    assert [tick.label for tick in ticks] == [
        "1:30",
        "1:32",
        "1:34",
        "1:36",
        "1:38",
        "1:40",
    ]
    for tick, seconds in zip(ticks, range(90, 102, 2), strict=True):
        assert first + tick.position * (end - first) == pytest.approx(seconds * 44100)

    panned = time_ticks(first + 4410, end + 4410, 800, measure)
    assert [tick.label for tick in panned] == [tick.label for tick in ticks]
    for old, new in zip(ticks, panned, strict=True):
        assert (old.position - new.position) * (end - first) == pytest.approx(4410)


def test_fractional_labels_cross_a_minute_without_rounding_to_sixty() -> None:
    ticks = time_ticks(round(59.97 * 44100), round(60.03 * 44100), 800, measure)
    assert [tick.label for tick in ticks] == [
        "0:59.97",
        "0:59.98",
        "0:59.99",
        "1:00.00",
        "1:00.01",
        "1:00.02",
        "1:00.03",
    ]


def test_long_recording_uses_hours_consistently() -> None:
    ticks = time_ticks(3598 * 44100, 3602 * 44100, 800, measure)
    assert [tick.label for tick in ticks] == [
        "0:59:58",
        "0:59:59",
        "1:00:00",
        "1:00:01",
        "1:00:02",
    ]


@pytest.mark.parametrize("width", (140, 280, 800, 1800))
@pytest.mark.parametrize("point_size", (10, 14, 18))
@pytest.mark.parametrize(
    ("first", "end"),
    (
        (0, 245 * 44100),
        (round(88.577 * 44100), round(101.218 * 44100)),
        (44100, 44101),
        (3598 * 44100, 3602 * 44100),
    ),
)
def test_time_labels_fit_with_no_overlap_or_duplicate_labels(
    qapp: QApplication, width: int, point_size: int, first: int, end: int
) -> None:
    metrics = QFontMetricsF(QFont("Arial", point_size))
    ticks = time_ticks(first, end, width, metrics.horizontalAdvance)
    # A narrow axis may have no room for one label in a wide font, such as
    # Windows' own Arial at 18 points; then it shows none.
    if width >= 280:
        assert ticks
    assert len({tick.label for tick in ticks}) == len(ticks)

    previous_right = -16.0
    for tick in ticks:
        assert 0 <= tick.position <= 1
        label_width = metrics.horizontalAdvance(tick.label)
        left = max(0, min(width - label_width, tick.position * width - label_width / 2))
        assert left >= previous_right + 16
        assert left + label_width <= width
        previous_right = left + label_width


def test_linear_frequency_ticks_adapt_without_changing_nyquist() -> None:
    short = frequency_ticks("linear", height=180, label_height=14)
    tall = frequency_ticks("linear", height=400, label_height=14)
    assert [tick.label for tick in short] == ["0", "5k", "10k", "15k", "20k"]
    assert [tick.label for tick in tall] == [
        "0",
        "2k",
        "4k",
        "6k",
        "8k",
        "10k",
        "12k",
        "14k",
        "16k",
        "18k",
        "20k",
        "22k",
    ]
    assert short[-1].position == pytest.approx(20000 / 22050)
    assert tall[-1].position == pytest.approx(22000 / 22050)


@pytest.mark.parametrize("scale", ("linear", "log", "mel"))
@pytest.mark.parametrize("height", (40, 80, 180, 400, 700))
def test_frequency_labels_fit_short_and_tall_panes(
    scale: FrequencyScale, height: int
) -> None:
    ticks = frequency_ticks(scale, height=height, label_height=14)
    assert ticks
    assert len({tick.label for tick in ticks}) == len(ticks)
    for tick in ticks:
        assert 0 <= tick.position <= 1
    for first, second in pairwise(ticks):
        assert (second.position - first.position) * height >= 28
