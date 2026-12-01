"""Map measured disc positions to an unchanged extracted audio image."""

from collections.abc import Mapping
from dataclasses import replace

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.emphasis import Emphasis

from .model import AudioSlice, DiscProject, DiscTrack, plan_disc


def starting_at_sector_zero(layout: DiscLayout) -> DiscLayout:
    """Begin the copy at sector zero when nothing before it could be read.

    A first track at sector zero has its whole pregap in the physical prefix
    before the program area. A drive that returns no positions there leaves
    that pregap open, although every sector of the program is accounted for.
    The copy then takes nothing from before sector zero, and the recorder
    writes the prefix as silence.
    """
    first = layout.tracks[0]
    if first.start != 0 or first.pregap_known:
        return layout

    first = replace(first, pregap_known=True)
    return replace(layout, tracks=(first, *layout.tracks[1:]))


def validate_copy_layout(
    layout: DiscLayout, open_boundary_reasons: Mapping[int, str] | None = None
) -> None:
    """Refuse a layout the copy could not reproduce.

    The reasons say, by track number, why gap detection left a track's
    boundaries open. They are reported with the tracks that are still open.
    """
    if len(layout.sessions) != 1 or any(
        track.kind != TrackKind.AUDIO for track in layout.tracks
    ):
        raise ValueError("CD copying supports single-session audio discs")
    if tuple(t.number for t in layout.tracks) != tuple(
        range(1, len(layout.tracks) + 1)
    ):
        raise ValueError("CD copying requires consecutive tracks starting at 01")

    reasons = open_boundary_reasons or {}
    incomplete = []
    for track in layout.tracks:
        if track.pregap_known and track.indices_complete:
            continue
        line = f"Track {track.number:02d} gaps and indices are incomplete"
        if track.number in reasons:
            line += f": {reasons[track.number]}"
        incomplete.append(line)
    if incomplete:
        raise ValueError("\n".join(incomplete))

    for track in layout.tracks:
        numbers = tuple(i.number for i in track.indices if i.number > 0)
        if numbers != tuple(range(1, len(numbers) + 1)):
            raise ValueError("The recorder cannot preserve nonconsecutive indices")
        if track.emphasis.status in (Emphasis.UNKNOWN, Emphasis.CONFLICT):
            raise ValueError(f"Resolve track {track.number:02d} pre-emphasis first")
    if layout.tracks[0].pregap_start > 0:
        raise ValueError("The beginning of the audio session has not been determined")


def project_from_image(
    layout: DiscLayout,
    source: str,
    image_start: int,
    image_frames: int,
    *,
    non_silent_prefix: bool,
) -> DiscProject:
    validate_copy_layout(layout)
    if image_start != layout.tracks[0].pregap_start * 588:
        raise ValueError("The copied image does not begin at the measured pregap")
    if image_start + image_frames != layout.lead_out * 588:
        raise ValueError("The copied image does not reach the audio lead-out")

    prefix = ()
    if non_silent_prefix:
        if not -150 * 588 <= image_start < 0:
            raise ValueError("The image has no supported physical prefix")
        padding = 150 * 588 + image_start
        prefix = (AudioSlice(None, 0, padding),) if padding else ()
        prefix += (AudioSlice(source, 0, -image_start),)

    tracks = []
    for position, track in enumerate(layout.tracks):
        start = max(0, track.pregap_start)
        end = (
            layout.tracks[position + 1].pregap_start
            if position + 1 < len(layout.tracks)
            else layout.lead_out
        )
        tracks.append(
            DiscTrack(
                audio=(
                    AudioSlice(source, start * 588 - image_start, (end - start) * 588),
                ),
                index_one=(track.start - start) * 588,
                indices=tuple(
                    (index.position - start) * 588
                    for index in track.indices
                    if index.number > 1
                ),
                pre_emphasis=track.emphasis.status == Emphasis.PRESENT,
                copy_permitted=track.copy_permitted,
            ),
        )
    project = DiscProject(tracks=tuple(tracks), prefix=prefix)
    planned = plan_disc(project)
    if planned.lead_out != layout.lead_out or any(
        actual.index_one != original.start
        for actual, original in zip(planned.tracks, layout.tracks, strict=True)
    ):
        raise ValueError("The copied layout cannot retain its original positions")
    return project
