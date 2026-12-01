"""Identify the unresolved boundaries needed for audio output and CUE sheets."""

from dataclasses import replace

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import (
    DATA_CODED_PREGAP_SECTORS,
    DiscLayout,
    TrackKind,
)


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
    nothing was measured.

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
            track = replace(
                track, pregap_known=True, indices_complete=True, gap_assumed=True
            )
        elif selected and bounds_audio and not track.pregap_known:
            track = replace(track, data_boundary_assumed=True)
        tracks.append(track)

    return replace(layout, tracks=tuple(tracks))


def assumption_notice(layout: DiscLayout, track_numbers: tuple[int, ...]) -> str:
    """Tell the user which open boundaries were settled, and how."""
    settled = tuple(track for track in layout.tracks if track.number in track_numbers)
    audio = ", ".join(
        f"{track.number:02d}" for track in settled if track.kind == TrackKind.AUDIO
    )

    sentences = []
    if audio:
        sentences.append(
            f"Gaps of tracks {audio} could not be determined; "
            "they are treated as having no gap"
        )
    sentences.extend(
        f"The pregap of data track {track.number:02d} could not be determined; "
        f"the audio before it is taken to end {DATA_CODED_PREGAP_SECTORS} "
        "sectors before that track"
        for track in settled
        if track.data_boundary_assumed
    )
    return ". ".join(sentences)
