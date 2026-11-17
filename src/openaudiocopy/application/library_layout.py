"""Build a provider's audio TOC from saved positions without guessing boundaries."""

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.library.model import DiscRecord


def lookup_layout(record: DiscRecord) -> DiscLayout:
    if record.toc_hash is None or record.lead_out is None:
        raise ValueError("Track positions are missing. Insert this CD to look it up.")
    tracks = []
    for index, track in enumerate(record.tracks):
        assert track.start is not None
        end = record.lead_out
        if index + 1 < len(record.tracks):
            end = record.tracks[index + 1].start
        assert end is not None
        if track.duration is not None and track.start + track.duration != end:
            raise ValueError(
                "This saved layout has separate audio regions. "
                "Insert the CD to look it up."
            )
        tracks.append(
            DiscTrack(
                number=track.number,
                start=track.start,
                end=SectorAddress(end),
                pregap_known=False,
                indices_complete=False,
            )
        )
    return DiscLayout(
        media_id="library-" + record.identifier,
        tracks=tuple(tracks),
        lead_out=record.lead_out,
    )
