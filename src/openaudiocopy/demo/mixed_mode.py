"""A data track recorded after the audio, in the same session as the audio."""

from dataclasses import replace

from openaudiocopy.core.models.disc import (
    DATA_CODED_PREGAP_SECTORS,
    DiscLayout,
    DiscSession,
    DiscTrack,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.units import SectorAddress

# The first part of the data pregap is recorded like the audio before it.
AUDIO_CODED_PREGAP_SECTORS = 75
DATA_TRACK_SECTORS = 1500


def with_data_after_audio(layout: DiscLayout) -> DiscLayout:
    """Append a data track whose pregap takes the end of the last audio track.

    The pregap is the shortest the standard allows: one second recorded as
    audio, then two seconds recorded as data. Every audio track keeps its TOC
    position, so the album's frozen metadata responses still describe the
    disc. An album that already has a data track is returned unchanged.
    """
    if len(layout.sessions) != 1 or any(
        track.kind != TrackKind.AUDIO for track in layout.tracks
    ):
        return layout

    start = layout.lead_out
    pregap = AUDIO_CODED_PREGAP_SECTORS + DATA_CODED_PREGAP_SECTORS
    data = DiscTrack(
        number=layout.tracks[-1].number + 1,
        start=SectorAddress(start),
        end=SectorAddress(start + DATA_TRACK_SECTORS),
        kind=TrackKind.DATA,
        indices=(
            TrackIndex(0, SectorAddress(start - pregap)),
            TrackIndex(1, SectorAddress(start)),
        ),
    )

    session = DiscSession(
        number=1,
        first_track=layout.tracks[0].number,
        last_track=data.number,
        lead_out=data.end,
    )
    return replace(
        layout,
        tracks=(*layout.tracks, data),
        lead_out=data.end,
        sessions=(session,),
    )


def data_pregap_sectors(layout: DiscLayout) -> range:
    """Sectors of the pregap of a data track that follows audio in its session."""
    for track in layout.tracks:
        data = layout.data_after(track)
        if data is not None:
            return range(data.pregap_start, data.start)
    return range(0)


def audio_coded_regions(
    layout: DiscLayout,
) -> tuple[tuple[SectorAddress, SectorAddress], ...]:
    """Sectors the simulated drive delivers as audio.

    The layout's audio regions stop at a data track's INDEX 00. The disc is
    recorded as audio up to the data-coded end of that pregap, and a drive
    reads that far.
    """
    pregap = data_pregap_sectors(layout)
    data_coded_start = pregap.stop - DATA_CODED_PREGAP_SECTORS
    regions = []
    for start, end in layout.audio_regions():
        if pregap and end == pregap.start and data_coded_start > end:
            end = SectorAddress(data_coded_start)
        regions.append((start, end))
    return tuple(regions)
