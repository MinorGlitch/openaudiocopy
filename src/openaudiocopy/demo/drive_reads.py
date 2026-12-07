"""Which read commands a simulated drive accepts, and where outside the tracks
they reach.

Most drives read at least part of the first track's pregap before sector zero,
where every disc holds track 1 INDEX 00 positions and, on ordinary discs,
digital silence. Few read past the lead-out, and some only with a vendor
command. A modern drive accepts READ CD and READ(10); an older one may read
audio only after a Density switch to audio blocks.
"""

from dataclasses import dataclass, replace

from openaudiocopy.core.layout.edges import MAX_EDGE_SECTORS, MIN_CD_LBA
from openaudiocopy.core.models.disc import DiscLayout, TrackIndex, TrackKind
from openaudiocopy.core.models.read_command import (
    DENSITY_METHODS,
    MMC_METHODS,
    ReadMethod,
)
from openaudiocopy.core.models.units import SectorAddress

from .catalog import Scenario

STANDARD_METHODS = frozenset((*MMC_METHODS, ReadMethod.READ_10))
# The earliest sector of the partial-pregap drive, as a USB drive read a
# pressed CD's first pregap with READ CD MSF.
PARTIAL_PREGAP_SECTOR = -100


@dataclass(frozen=True, slots=True)
class DriveReach:
    """The read commands one simulated drive accepts and the sectors they reach."""

    methods: frozenset[ReadMethod] = STANDARD_METHODS
    # The earliest sector before zero whose audio and subchannel the drive
    # reads; zero for a drive that reads nothing there.
    first_sector: int = MIN_CD_LBA
    # The commands that read up to MAX_EDGE_SECTORS past the lead-out.
    lead_out_methods: frozenset[ReadMethod] = frozenset()

    def readable_regions(
        self,
        regions: tuple[tuple[SectorAddress, SectorAddress], ...],
        layout: DiscLayout,
        method: ReadMethod,
    ) -> tuple[tuple[SectorAddress, SectorAddress], ...]:
        """Audio regions widened by what this drive reads outside the tracks."""
        first, last = layout.tracks[0], layout.tracks[-1]
        reads_pregap = first.kind == TrackKind.AUDIO
        reads_lead_out = (
            last.kind == TrackKind.AUDIO and method in self.lead_out_methods
        )

        widened = []
        for number, (lower, upper) in enumerate(regions):
            # The first track's audio reaches back through its whole pregap.
            if number == 0 and reads_pregap and lower <= 0:
                lower = SectorAddress(min(lower, self.first_sector))
            if reads_lead_out and upper == layout.lead_out:
                upper = SectorAddress(upper + MAX_EDGE_SECTORS)
            widened.append((lower, upper))
        return tuple(widened)


# Conditions whose drive reads past the lead-out with any command it accepts.
LEAD_OUT_READERS = (
    Scenario.LEAD_IN,
    Scenario.LEAD_OUT,
    Scenario.HTOA_NEGATIVE,
    Scenario.HTOA_PARTIAL,
    Scenario.HTOA_UNREADABLE,
)
# Conditions whose drive reads nothing outside the tracks.
TRACK_ONLY_READERS = (
    Scenario.LEAD_IN_UNREADABLE,
    Scenario.LEAD_OUT_UNREADABLE,
    Scenario.TRACKS_ONLY,
)


def drive_reach(scenario: Scenario) -> DriveReach:
    """What the simulated drive of one condition reads, and with which commands."""
    if scenario in LEAD_OUT_READERS:
        return DriveReach(lead_out_methods=STANDARD_METHODS)
    if scenario in TRACK_ONLY_READERS:
        return DriveReach(first_sector=0)
    if scenario == Scenario.DENSITY_ONLY:
        return DriveReach(methods=frozenset(DENSITY_METHODS))
    if scenario == Scenario.LEAD_OUT_D8:
        return DriveReach(
            methods=STANDARD_METHODS | {ReadMethod.D8},
            lead_out_methods=frozenset((ReadMethod.D8,)),
        )
    if scenario == Scenario.PARTIAL_PREGAP:
        return DriveReach(first_sector=PARTIAL_PREGAP_SECTOR)
    return DriveReach()


def with_whole_first_pregap(layout: DiscLayout) -> DiscLayout:
    """The disc as recorded: track 1 INDEX 00 runs from sector −150.

    The TOC says nothing of it. An album authors its first pregap from sector
    zero at the earliest, as ordinary gap detection finds it; on the disc the
    pregap goes on back to sector −150.
    """
    first = layout.tracks[0]
    if first.kind != TrackKind.AUDIO or first.pregap_start == MIN_CD_LBA:
        return layout

    indices = (TrackIndex(0, SectorAddress(MIN_CD_LBA)),) + tuple(
        index for index in first.indices if index.number != 0
    )
    first = replace(first, indices=indices)
    return replace(layout, tracks=(first, *layout.tracks[1:]))
