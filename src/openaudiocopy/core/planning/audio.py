"""Resolve output, verification and readable audio ranges from declared indices."""

from dataclasses import dataclass

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SampleRange, sector_position


@dataclass(frozen=True, slots=True)
class TrackAudioRanges:
    output: SampleRange
    verification: SampleRange
    available: SampleRange


def track_audio_ranges(
    layout: DiscLayout,
    track: DiscTrack,
    gaps: GapPolicy = GapPolicy.PREVIOUS,
) -> TrackAudioRanges:
    """Gap ownership is based on the full layout, independent of selection order.

    The verification span always starts at INDEX 01. It includes the following
    pregap up to this track's TOC end. Only the output span follows gap policy.
    Available audio can cross adjacent audio tracks, but never a data track
    or an undeclared hole in the layout.
    """
    if track.kind != TrackKind.AUDIO:
        raise ValueError("Only audio tracks have extraction ranges")

    if not isinstance(gaps, GapPolicy):
        raise ValueError("Unknown gap policy")

    index = layout.tracks.index(track)
    session = layout.session_for(track)
    following = layout.tracks[index + 1] if track.number < session.last_track else None
    verification_end = following.start if following is not None else session.lead_out
    if gaps == GapPolicy.NEXT and not track.pregap_known:
        raise ValueError(f"Track {track.number:02d} pregap has not been determined")
    if (
        following is not None
        and not following.pregap_known
        and (gaps != GapPolicy.PREVIOUS or following.kind == TrackKind.DATA)
    ):
        raise ValueError(
            f"Track {following.number:02d} pregap has not been determined; "
            f"discover it before extracting track {track.number:02d} with this policy"
        )
    body_end = track.end
    if following is not None:
        body_end = min(body_end, following.pregap_start)

    output_start = track.pregap_start if gaps == GapPolicy.NEXT else track.start
    output_end = track.end if gaps == GapPolicy.PREVIOUS else body_end
    if following is not None and following.kind == TrackKind.DATA:
        output_end = min(output_end, following.pregap_start)
    if output_end <= output_start:
        raise ValueError("Gap policy leaves no audio for the selected track")

    available = next(
        (
            (start, end)
            for start, end in layout.audio_regions()
            if start <= output_start and output_end <= end
        ),
        None,
    )
    if available is None:
        raise ValueError("Selected track does not have a determined audio extent")
    available_start, available_end = available

    return TrackAudioRanges(
        SampleRange(sector_position(output_start), sector_position(output_end)),
        # Missing readable sectors never shorten the session-aware TOC window.
        SampleRange(sector_position(track.start), sector_position(verification_end)),
        SampleRange(sector_position(available_start), sector_position(available_end)),
    )
