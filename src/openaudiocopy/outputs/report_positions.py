"""Project native read findings onto EAC's per-second map of a file.

EAC keeps one value for each second of an item. Value 5 is written as a
timing problem, any other value as a suspicious position. Each run of marked
seconds becomes one line, labelled by the run's first second.

OpenAudioCopy marks a second as a timing problem when a command returned
audio from another position than it addressed, or when the secure reader
reported audio that stayed out of step with the audio before it. Every other
unresolved frame marks a suspicious position.
"""

from collections.abc import Iterable

from openaudiocopy.core.jobs.model import PassResult
from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SAMPLE_RATE,
    SampleRange,
)

TIMING_PROBLEM = "     Timing problem "
SUSPICIOUS_POSITION = "     Suspicious position "

# EAC's map value for a timing problem; other positive values are suspicious.
TIMING_VALUE = 5
SUSPICIOUS_VALUE = 1


def position_time(seconds: int) -> str:
    """Write a position in a file as EAC writes its position runs."""
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"


def _file_seconds(
    file: AudioFile, ranges: Iterable[SampleRange], correction: int
) -> Iterable[int]:
    for region in ranges:
        for span in file.spans:
            first = max(region.start - correction, span.source.start)
            last = min(region.end - correction, span.source.end)
            if first >= last:
                continue
            start = span.file_start + first - span.source.start
            end = span.file_start + last - span.source.start
            yield from range(start // SAMPLE_RATE, (end - 1) // SAMPLE_RATE + 1)


def file_positions(
    files: Iterable[AudioFile], region: SampleRange, correction: int
) -> list[tuple[AudioFile, int]]:
    """Return each file that holds source frames, and the second they begin at."""
    positions = []
    for file in files:
        second = next(iter(_file_seconds(file, (region,), correction)), None)
        if second is not None:
            positions.append((file, second))
    return positions


def sector_bounds(region: SampleRange) -> tuple[int, int]:
    """Return the first and last disc sectors that hold source frames."""
    return region.start // FRAMES_PER_SECTOR, (region.end - 1) // FRAMES_PER_SECTOR


def position_map(
    file: AudioFile, reads: Iterable[PassResult], correction: int
) -> dict[int, int]:
    """Return the marked seconds of a file and EAC's map value for each."""
    marks: dict[int, int] = {}
    timing: list[SampleRange] = []
    for read in reads:
        for second in _file_seconds(file, read.recovery.suspicious_ranges, correction):
            marks.setdefault(second, SUSPICIOUS_VALUE)
        timing.extend(read.position_failures)
        timing.extend(read.recovery.out_of_step_ranges)
    for second in _file_seconds(file, timing, correction):
        marks[second] = TIMING_VALUE
    return marks


def position_lines(marks: dict[int, int]) -> list[str]:
    lines = []
    seconds = sorted(marks)
    index = 0
    while index < len(seconds):
        first = seconds[index]
        last = first
        while index + 1 < len(seconds) and seconds[index + 1] == last + 1:
            index += 1
            last = seconds[index]
        index += 1

        label = TIMING_PROBLEM if marks[first] == TIMING_VALUE else SUSPICIOUS_POSITION
        text = position_time(first)
        if last != first:
            text += " - " + position_time(last)
        lines.append(label + text)
    return lines
