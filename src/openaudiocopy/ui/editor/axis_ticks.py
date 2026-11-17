"""Rounded axis labels, spaced for the visible audio and available pixels."""

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import count

from openaudiocopy.core.spectral.frequency import (
    NYQUIST,
    FrequencyScale,
    frequency_fraction,
)
from openaudiocopy.core.spectral.model import SAMPLE_RATE

_MICROSECONDS = 1_000_000


@dataclass(frozen=True)
class AxisTick:
    position: float
    label: str


def time_ticks(
    first_frame: int,
    end_frame: int,
    width: float,
    measure: Callable[[str], float],
) -> tuple[AxisTick, ...]:
    if end_frame <= first_frame or width <= 0:
        return ()

    hours = end_frame >= 3600 * SAMPLE_RATE
    for step in _time_steps():
        divisor = SAMPLE_RATE * step
        first = -(-first_frame * _MICROSECONDS // divisor)
        last = end_frame * _MICROSECONDS // divisor
        if first > last:
            return ()
        if last - first + 1 > max(1, int(width / 90) + 1):
            continue

        decimals = 0
        while step % (10 ** (6 - decimals)):
            decimals += 1
        ticks = tuple(
            AxisTick(
                position=(index * divisor - first_frame * _MICROSECONDS)
                / ((end_frame - first_frame) * _MICROSECONDS),
                label=_clock_label(index * step, decimals, hours),
            )
            for index in range(first, last + 1)
        )
        previous_right = -math.inf
        for tick in ticks:
            label_width = measure(tick.label)
            if label_width > width:
                return ()
            left = max(
                0.0, min(width - label_width, tick.position * width - label_width / 2)
            )
            if left < previous_right + 16:
                break
            previous_right = left + label_width
        else:
            return ticks

    return ()


def _time_steps() -> Iterator[int]:
    for exponent in range(6):
        for multiplier in (1, 2, 5):
            yield multiplier * 10**exponent
    for seconds in (1, 2, 5, 10, 15, 20, 30, 60, 120, 300, 600, 900, 1800):
        yield seconds * _MICROSECONDS
    for exponent in count():
        for multiplier in (1, 2, 5):
            yield multiplier * 10**exponent * 3600 * _MICROSECONDS


def _clock_label(microseconds: int, decimals: int, hours: bool) -> str:
    seconds, fraction = divmod(microseconds, _MICROSECONDS)
    minutes, seconds = divmod(seconds, 60)
    if hours:
        hour, minutes = divmod(minutes, 60)
        label = f"{hour}:{minutes:02}:{seconds:02}"
    else:
        label = f"{minutes}:{seconds:02}"
    if decimals:
        label += f".{fraction:06}"[: decimals + 1]
    return label


def frequency_ticks(
    scale: FrequencyScale, height: float, label_height: float
) -> tuple[AxisTick, ...]:
    if height <= 0:
        return ()

    spacing = max(1.0, label_height * 2)
    if scale == "linear":
        minimum_step = NYQUIST * spacing / height
        power = 10 ** math.floor(math.log10(minimum_step))
        step = next(
            value * power for value in (1, 2, 5, 10) if value * power >= minimum_step
        )
        frequencies = [index * step for index in range(int(NYQUIST / step) + 1)]
    else:
        # Prefer decades, then their rounded subdivisions. Spacing is measured in
        # display coordinates so log and Mel labels follow the spectral pixels.
        minimum = 20 if scale == "log" else 0
        frequencies = [minimum]
        for multiplier in (1, 2, 5, 3, 4, 6, 7, 8, 9):
            frequencies.extend(
                multiplier * 10**exponent
                for exponent in range(2, 5)
                if minimum < multiplier * 10**exponent <= NYQUIST
            )
        if scale == "log":
            frequencies.extend((50, 30, 40, 60, 70, 80, 90))

    ticks: list[AxisTick] = []
    for hz in frequencies:
        position = frequency_fraction(hz, scale)
        if any(abs(position - tick.position) * height < spacing for tick in ticks):
            continue
        label = f"{hz / 1000:g}k" if hz >= 1000 else f"{hz:g}"
        ticks.append(AxisTick(position=position, label=label))
    return tuple(sorted(ticks, key=lambda tick: tick.position))
