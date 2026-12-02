"""Identify the unresolved boundaries needed for audio output and CUE sheets."""

from dataclasses import replace

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import (
    DATA_CODED_PREGAP_SECTORS,
    DiscLayout,
    DiscTrack,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.units import SectorAddress


def unresolved_audio_layout(
    layout: DiscLayout,
    *,
    include_indices: bool,
    gap_policy: GapPolicy | None = None,
    selected_tracks: tuple[int, ...] | None = None,
) -> tuple[int, ...]:
    """A following data pregap bounds audio only within the same session.

    A later data session's unknown lead-in cannot block audio-session output.
    Higher indices are needed for CUE sheets, not for ordinary gap ownership.
    PREVIOUS needs a data boundary even when ordinary audio gaps are optional.
    A data boundary that is already assumed is not looked for again.
    Omit gap_policy when the operation requires every audio pregap.
    Omit selected_tracks to inspect the whole disc. Otherwise only the selected
    audio tracks and neighbouring pregaps that bound their output are required.
    """
    selected = set(selected_tracks) if selected_tracks is not None else None
    unresolved = set()
    for index, track in enumerate(layout.tracks):
        if track.kind != TrackKind.AUDIO or (
            selected is not None and track.number not in selected
        ):
            continue
        needs_gap = not track.pregap_known and gap_policy in (None, GapPolicy.NEXT)
        if needs_gap or (include_indices and not track.indices_complete):
            unresolved.add(track.number)

        session = layout.session_for(track)
        if track.number < session.last_track:
            following = layout.tracks[index + 1]
            bounds_output = (
                gap_policy != GapPolicy.PREVIOUS or following.kind == TrackKind.DATA
            )
            if (
                not following.pregap_known
                and not following.data_boundary_assumed
                and bounds_output
            ):
                unresolved.add(following.number)

    return tuple(sorted(unresolved))


def without_undetermined_gaps(
    layout: DiscLayout, track_numbers: tuple[int, ...]
) -> DiscLayout:
    """Settle the boundaries gap detection left open, so that output can go on.

    Output is never withheld because a gap could not be read. An audio track
    is treated as having no gap: it keeps the indices that were found, gets no
    INDEX 00 when its pregap is unknown, and is marked so that reports can say
    nothing was measured. The disc's first track is the exception: every
    sector before it belongs to its pregap, which therefore starts at sector
    zero, as the TOC establishes.

    A data track's pregap is where the audio before it ends, and assuming none
    would read data as audio. Its pregap stays unknown. The audio before it is
    taken to end where the shortest data-coded pregap would begin, and the
    data track is marked with that assumption.
    """
    tracks = []
    for index, track in enumerate(layout.tracks):
        selected = track.number in track_numbers
        open_boundaries = not (track.pregap_known and track.indices_complete)
        preceding = layout.tracks[index - 1] if index else None
        bounds_audio = preceding is not None and layout.data_after(preceding) == track

        if selected and track.kind == TrackKind.AUDIO and open_boundaries:
            indices = track.indices
            assumed = not track.indices_complete
            if index == 0 and not track.pregap_known:
                indices = _first_pregap(track)
            elif not track.pregap_known:
                assumed = True
            track = replace(
                track,
                indices=indices,
                pregap_known=True,
                indices_complete=True,
                gap_assumed=assumed,
            )
        elif selected and bounds_audio and not track.pregap_known:
            track = replace(track, data_boundary_assumed=True)
        tracks.append(track)

    return replace(layout, tracks=tuple(tracks))


def _first_pregap(track: DiscTrack) -> tuple[TrackIndex, ...]:
    """The first track's indices with its pregap from sector zero.

    Nothing precedes the first pregap of the disc, so it is not a measurement
    that is missing: only negative positions remain unknown, as they are after
    ordinary detection.
    """
    if track.start <= 0:
        return track.indices
    return (TrackIndex(0, SectorAddress(0)), *track.indices)


def assumption_notice(layout: DiscLayout, track_numbers: tuple[int, ...]) -> str:
    """Tell the user which open boundaries were settled, and how."""
    settled = tuple(track for track in layout.tracks if track.number in track_numbers)
    assumed = tuple(track for track in settled if track.gap_assumed)
    without_gap = ", ".join(
        f"{track.number:02d}" for track in assumed if track.pregap_start == track.start
    )
    with_gap = ", ".join(
        f"{track.number:02d}" for track in assumed if track.pregap_start < track.start
    )

    sentences = []
    if without_gap:
        sentences.append(
            f"Gaps of tracks {without_gap} could not be determined; "
            "they are treated as having no gap"
        )
    if with_gap:
        sentences.append(
            f"Higher indices of tracks {with_gap} could not be determined; "
            "none are recorded"
        )
    sentences.extend(
        f"The pregap of data track {track.number:02d} could not be determined; "
        f"the audio before it is taken to end {DATA_CODED_PREGAP_SECTORS} "
        "sectors before that track"
        for track in settled
        if track.data_boundary_assumed
    )
    return ". ".join(sentences)
