"""Bounded optical-disc edges; session holes and data remain inaccessible."""

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.units import SectorAddress

# More than typical drive corrections need, without an unbounded lead-out scan.
MAX_EDGE_SECTORS = 75
MIN_CD_LBA = -150


def edge_regions(
    layout: DiscLayout,
) -> tuple[tuple[SectorAddress, SectorAddress], ...]:
    regions = []
    first, last = layout.tracks[0], layout.tracks[-1]
    for lower, upper in layout.audio_regions():
        if (
            first.kind == TrackKind.AUDIO
            and lower == first.pregap_start
            and MIN_CD_LBA < lower <= 0
        ):
            lower = SectorAddress(max(MIN_CD_LBA, lower - MAX_EDGE_SECTORS))
        if last.kind == TrackKind.AUDIO and upper == layout.lead_out:
            upper = SectorAddress(upper + MAX_EDGE_SECTORS)
        regions.append((lower, upper))
    return tuple(regions)
