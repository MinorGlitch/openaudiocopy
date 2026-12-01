"""Audio before a data track ends at a measured or an assumed data boundary."""

from dataclasses import replace

import pytest
from support.subchannel import track

from openaudiocopy.core.layout.interfaces import InconclusiveLayout
from openaudiocopy.core.layout.intervals import playback_bounds
from openaudiocopy.core.layout.requirements import (
    assumption_notice,
    unresolved_audio_layout,
    without_undetermined_gaps,
)
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import (
    DATA_CODED_PREGAP_SECTORS,
    DiscLayout,
    DiscSession,
    TrackIndex,
    audio_end_before_data,
)
from openaudiocopy.core.models.units import SectorAddress

# Two audio tracks, then a data track in the same session. The data track's
# real pregap would begin at 775; nothing in these layouts says so.
DATA_START = 1000
ASSUMED_END = 850


def mixed_mode(*, assumed: bool = False) -> DiscLayout:
    data = replace(
        track(3, DATA_START, 1500, data=True),
        pregap_known=False,
        data_boundary_assumed=assumed,
    )
    return DiscLayout(
        "audio-then-data",
        (track(1, 0, 400, (1, 0)), track(2, 400, DATA_START, (1, 400)), data),
        SectorAddress(1500),
    )


def test_the_shortest_data_coded_pregap_is_two_seconds() -> None:
    assert DATA_CODED_PREGAP_SECTORS == 150
    assert ASSUMED_END == DATA_START - DATA_CODED_PREGAP_SECTORS


def test_an_open_data_pregap_excludes_the_audio_track_until_it_is_settled() -> None:
    layout = mixed_mode()
    second, data = layout.tracks[1:]

    assert audio_end_before_data(second, data) is None
    assert layout.audio_regions() == ((0, 400),)
    assert playback_bounds(layout, 100) == (0, 400)
    with pytest.raises(InconclusiveLayout):
        playback_bounds(layout, 500)
    assert unresolved_audio_layout(layout, include_indices=False) == (3,)


def test_an_assumed_data_boundary_ends_audio_150_sectors_before_the_data() -> None:
    open_layout = mixed_mode()

    layout = without_undetermined_gaps(open_layout, (3,))

    second, data = layout.tracks[1:]
    assert layout == mixed_mode(assumed=True)
    assert data.data_boundary_assumed and not data.pregap_known
    assert data.pregap_start == data.start and not data.gap_assumed
    assert audio_end_before_data(second, data) == ASSUMED_END
    assert layout.audio_regions() == ((0, ASSUMED_END),)
    assert playback_bounds(layout, 500) == (0, ASSUMED_END)
    for policy in (None, *GapPolicy):
        for include_indices in (False, True):
            assert not unresolved_audio_layout(
                layout, include_indices=include_indices, gap_policy=policy
            )


def test_the_boundary_is_assumed_only_for_the_tracks_asked_for() -> None:
    layout = mixed_mode()

    assert without_undetermined_gaps(layout, (1, 2)) == layout


def test_a_measured_data_pregap_is_the_end_and_replaces_an_assumption() -> None:
    layout = mixed_mode(assumed=True)
    second, data = layout.tracks[1:]

    # A track cannot hold both a measured pregap and an assumed boundary.
    with pytest.raises(ValueError, match="no data boundary to assume"):
        replace(
            data,
            indices=(TrackIndex(0, SectorAddress(775)), TrackIndex(1, data.start)),
            pregap_known=True,
        )

    # Gap detection that later finds the pregap clears the assumption.
    measured = replace(
        data,
        indices=(TrackIndex(0, SectorAddress(775)), TrackIndex(1, data.start)),
        pregap_known=True,
        data_boundary_assumed=False,
    )
    assert audio_end_before_data(second, measured) == 775
    found = replace(layout, tracks=(*layout.tracks[:2], measured))
    assert found.audio_regions() == ((0, 775),)
    assert playback_bounds(found, 500) == (0, 775)


def test_the_assumed_end_never_precedes_the_audio_tracks_own_start() -> None:
    data = replace(
        track(2, 500, 900, data=True), pregap_known=False, data_boundary_assumed=True
    )
    short = track(1, 400, 500, (1, 400))

    assert audio_end_before_data(short, data) == 400

    layout = DiscLayout("short-audio", (short, data), SectorAddress(900))
    assert layout.audio_regions() == ()


def test_an_audio_track_that_ends_earlier_is_not_extended_to_the_boundary() -> None:
    data = replace(
        track(2, 1000, 1400, data=True), pregap_known=False, data_boundary_assumed=True
    )
    early = track(1, 0, 700, (1, 0))

    assert audio_end_before_data(early, data) == 700


def test_only_a_data_track_after_audio_in_its_session_can_carry_the_assumption() -> (
    None
):
    with pytest.raises(ValueError, match="Only a data track"):
        replace(track(1, 0, 400), pregap_known=False, data_boundary_assumed=True)

    leading = replace(
        track(1, 0, 400, data=True), pregap_known=False, data_boundary_assumed=True
    )
    with pytest.raises(ValueError, match="needs audio before it"):
        DiscLayout("leading-data", (leading, track(2, 400, 800)), SectorAddress(800))

    later_session = replace(
        track(2, 12000, 13000, data=True),
        pregap_known=False,
        data_boundary_assumed=True,
    )
    with pytest.raises(ValueError, match="needs audio before it"):
        DiscLayout(
            "cd-extra",
            (track(1, 0, 600), later_session),
            SectorAddress(13000),
            (
                DiscSession(1, 1, 1, SectorAddress(600)),
                DiscSession(2, 2, 2, SectorAddress(13000)),
            ),
        )


def test_a_later_data_session_is_never_given_an_assumed_boundary() -> None:
    layout = DiscLayout(
        "cd-extra",
        (
            track(1, 0, 600, (1, 0)),
            replace(track(2, 12000, 13000, data=True), pregap_known=False),
        ),
        SectorAddress(13000),
        (
            DiscSession(1, 1, 1, SectorAddress(600)),
            DiscSession(2, 2, 2, SectorAddress(13000)),
        ),
    )

    assert without_undetermined_gaps(layout, (1, 2)) == layout
    assert layout.audio_regions() == ((0, 600),)


def test_the_notice_names_assumed_gaps_and_the_assumed_data_boundary_apart() -> None:
    layout = DiscLayout(
        "open-gaps",
        (
            track(1, 0, 400, (1, 0)),
            replace(track(2, 400, 1000), pregap_known=False),
            replace(track(3, 1000, 1500, data=True), pregap_known=False),
        ),
        SectorAddress(1500),
    )

    notice = assumption_notice(without_undetermined_gaps(layout, (2, 3)), (2, 3))

    assert notice == (
        "Gaps of tracks 02 could not be determined; they are treated as having "
        "no gap. The pregap of data track 03 could not be determined; the audio "
        "before it is taken to end 150 sectors before that track"
    )
    assert assumption_notice(without_undetermined_gaps(layout, (2,)), (2,)) == (
        "Gaps of tracks 02 could not be determined; they are treated as having no gap"
    )
