"""Known transport intervals, including conservative drive-playback bounds."""

from openaudiocopy.core.models.disc import DiscLayout, TrackKind

from .contracts import InconclusiveLayout


def session_bounds(layout: DiscLayout, address: int) -> tuple[int, int]:
    for section in layout.sessions:
        first = next(t for t in layout.tracks if t.number == section.first_track)
        lower = 0 if section.number == 1 else first.start
        if lower <= address < section.lead_out:
            return lower, section.lead_out
    raise InconclusiveLayout("Position is outside a readable session")


def playback_bounds(layout: DiscLayout, address: int) -> tuple[int, int]:
    """Never play data or cross an unbounded audio/data pregap.

    Adjacent audio tracks form one safe interval even before their internal gaps
    are known. A later session's lead-in remains outside the readable contract.
    """
    lower, upper = session_bounds(layout, address)
    members = [t for t in layout.tracks if lower <= t.start < upper]
    start: int | None = None
    end = lower
    intervals: list[tuple[int, int]] = []
    for index, track in enumerate(members):
        if track.kind != TrackKind.AUDIO:
            if start is not None:
                end = (
                    track.pregap_start
                    if track.pregap_known
                    else members[index - 1].start
                )
                if start < end:
                    intervals.append((start, end))
                start = None
            continue
        if start is None:
            start = lower if index == 0 else track.start
        end = track.end
    if start is not None:
        intervals.append((start, end))
    for start, end in intervals:
        if start <= address < end:
            return start, end
    raise InconclusiveLayout("Method C needs a known audio interval")
