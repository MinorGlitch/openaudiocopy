"""Project exact native read-error regions into EAC's inclusive second ranges."""

from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.models.units import SAMPLE_RATE, SampleRange


def _time(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"


def suspicious_positions(
    file: AudioFile, ranges: tuple[SampleRange, ...], correction: int
) -> tuple[str, ...]:
    seconds: list[tuple[int, int]] = []
    for region in ranges:
        for span in file.spans:
            first = max(region.start - correction, span.source.start)
            last = min(region.end - correction, span.source.end)
            if first >= last:
                continue
            start = span.file_start + first - span.source.start
            end = span.file_start + last - span.source.start
            seconds.append((start // SAMPLE_RATE, (end - 1) // SAMPLE_RATE))

    merged: list[tuple[int, int]] = []
    for first, last in sorted(seconds):
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return tuple(
        _time(first) if first == last else f"{_time(first)} - {_time(last)}"
        for first, last in merged
    )
