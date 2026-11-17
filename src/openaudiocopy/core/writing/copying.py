"""Map measured disc positions to an unchanged extracted audio image."""

from openaudiocopy.core.models.disc import DiscLayout, TrackKind
from openaudiocopy.core.models.emphasis import Emphasis

from .model import AudioSlice, DiscProject, DiscTrack, plan_disc


def validate_copy_layout(layout: DiscLayout) -> None:
    if len(layout.sessions) != 1 or any(
        track.kind != TrackKind.AUDIO for track in layout.tracks
    ):
        raise ValueError("CD copying supports single-session audio discs")
    if tuple(t.number for t in layout.tracks) != tuple(
        range(1, len(layout.tracks) + 1)
    ):
        raise ValueError("CD copying requires consecutive tracks starting at 01")
    for track in layout.tracks:
        if not track.pregap_known or not track.indices_complete:
            raise ValueError(
                f"Track {track.number:02d} gaps and indices are incomplete"
            )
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
