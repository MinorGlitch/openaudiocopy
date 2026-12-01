"""Builders for the disc layouts and extraction plans that tests share.

A test that spells out a layout because its exact geometry is the point of the
test keeps it spelled out; these builders are for the common shapes.
"""

from pathlib import Path

from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)


def disc_layout(media_id: str, *boundaries: int) -> DiscLayout:
    """Consecutive audio tracks between the boundaries; the last is the lead-out."""
    if len(boundaries) < 2:
        raise ValueError("A layout needs a start and an end for each track")

    tracks = tuple(
        DiscTrack(number, SectorAddress(start), SectorAddress(end))
        for number, (start, end) in enumerate(
            zip(boundaries, boundaries[1:], strict=False), 1
        )
    )
    return DiscLayout(media_id, tracks, SectorAddress(boundaries[-1]))


def plan_for(
    drive: AudioDrive,
    selected: list[int],
    destination: Path,
    settings: ExtractionSettings | None = None,
) -> ExtractionPlan:
    """A track plan with default titles for the drive's own information and layout."""
    return make_plan(drive.info, drive.layout, selected, {}, destination, settings)
