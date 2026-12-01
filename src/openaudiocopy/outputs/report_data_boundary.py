"""Record what was read of a track that ends before an unmeasured data pregap."""

from openaudiocopy.core.models.disc import DiscLayout, audio_end_before_data
from openaudiocopy.core.models.output import OutputSpan
from openaudiocopy.core.models.units import FRAMES_PER_SECTOR, sector_position
from openaudiocopy.core.planning.data_boundary import assumed_data_boundary


def data_boundary_lines(
    layout: DiscLayout, spans: tuple[OutputSpan, ...], *, with_sectors: bool
) -> list[str]:
    """Report the sectors read and the data pregap that was not measured.

    Only facts are printed here. The assumption that ended the track is one
    of the report's warnings. A file that stops short of the assumed boundary
    is not affected by it and gets no line.
    """
    lines = []
    for track in layout.tracks:
        data = assumed_data_boundary(layout, track)
        if data is None:
            continue
        end = audio_end_before_data(track, data)
        read = tuple(span for span in spans if span.track_number == track.number)
        if end is None or not read:
            continue
        if max(span.source.end for span in read) < sector_position(end):
            continue

        if with_sectors:
            first = min(span.source.start for span in read) // FRAMES_PER_SECTOR
            last = (max(span.source.end for span in read) - 1) // FRAMES_PER_SECTOR
            lines.append(f"     Sectors {first} - {last}")
        lines.append(
            f"     Pre-gap of following data track {data.number:02d} not measured"
        )

    return lines
