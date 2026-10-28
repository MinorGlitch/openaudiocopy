"""EAC's catalog clipping rules, without changing TOC identity or gap ownership."""

from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.units import (
    SAMPLE_RATE,
    SampleFramePosition,
    SampleRange,
)


def catalog_range(extent: SampleRange, settings: CatalogSettings) -> SampleRange:
    start, end = extent.start, extent.end
    offset = settings.start_seconds * SAMPLE_RATE
    length = settings.length_seconds * SAMPLE_RATE

    # An excerpt that reaches the track end falls back to the track start.
    # Both bounds use strict comparisons to preserve that clipping rule.
    if start + offset + length < end:
        start = SampleFramePosition(start + offset)
    if start + length < end:
        end = SampleFramePosition(start + length)

    return SampleRange(start, end)
