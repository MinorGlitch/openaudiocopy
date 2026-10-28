"""Unknown boundaries matter only when discovery can extend the required audio."""

from dataclasses import replace

import pytest

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    DiscTrack,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFrameOffset, SectorAddress
from openaudiocopy.core.planning.requirements import ExtractionLayoutRequirements


def mixed_layout() -> DiscLayout:
    return DiscLayout(
        "offset-boundaries",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(150)),
            DiscTrack(2, SectorAddress(150), SectorAddress(300)),
            DiscTrack(
                3,
                SectorAddress(300),
                SectorAddress(400),
                kind=TrackKind.DATA,
                pregap_known=False,
            ),
        ),
        SectorAddress(400),
    )


@pytest.mark.parametrize("policy", list(GapPolicy))
@pytest.mark.parametrize("offset,expected", [(0, ()), (-47, ()), (47, (3,))])
def test_offset_requires_only_the_neighboring_audio_it_uses(
    policy: GapPolicy, offset: int, expected: tuple[int, ...]
) -> None:
    request = ExtractionLayoutRequirements(
        gap_policy=policy,
        selected_tracks=(1,),
        correction=SampleFrameOffset(offset),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(),
    )
    layout = mixed_layout()
    assert request.unresolved(layout) == expected
    resolved = replace(
        layout,
        tracks=(*layout.tracks[:2], replace(layout.tracks[2], pregap_known=True)),
    )
    assert request.unresolved(resolved) == ()


def test_short_excerpt_does_not_inherit_whole_track_offset_requirements() -> None:
    request = ExtractionLayoutRequirements(
        gap_policy=GapPolicy.PREVIOUS,
        selected_tracks=(1,),
        correction=SampleFrameOffset(47),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(0, 1, 0, 0),
    )
    assert request.unresolved(mixed_layout()) == ()


def test_partial_discovery_recomputes_the_corrected_read_requirements() -> None:
    layout = mixed_layout()
    request = ExtractionLayoutRequirements(
        gap_policy=GapPolicy.NEXT,
        selected_tracks=(1,),
        correction=SampleFrameOffset(47),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(),
    )
    initial = replace(
        layout,
        tracks=(replace(layout.tracks[0], pregap_known=False), *layout.tracks[1:]),
    )
    assert request.unresolved(initial) == (1,)
    assert request.unresolved(layout) == (3,)
    complete = replace(
        layout,
        tracks=(*layout.tracks[:2], replace(layout.tracks[2], pregap_known=True)),
    )
    assert request.unresolved(complete) == ()


def test_negative_correction_discovers_unknown_initial_hidden_audio() -> None:
    layout = DiscLayout(
        "hidden-audio",
        (DiscTrack(1, SectorAddress(2), SectorAddress(100), pregap_known=False),),
        SectorAddress(100),
    )
    request = ExtractionLayoutRequirements(
        gap_policy=GapPolicy.PREVIOUS,
        correction=SampleFrameOffset(-47),
    )
    assert request.unresolved(layout) == (1,)
    for start in (0, 2):
        resolved = replace(
            layout,
            tracks=(
                replace(
                    layout.tracks[0],
                    pregap_known=True,
                    indices=(TrackIndex(0, SectorAddress(start)),),
                ),
            ),
        )
        assert request.unresolved(resolved) == ()


def test_correction_never_bridges_a_session_or_known_data_boundary() -> None:
    layout = mixed_layout()
    layout = replace(
        layout,
        sessions=(
            DiscSession(1, 1, 1, SectorAddress(150)),
            DiscSession(2, 2, 3, SectorAddress(400)),
        ),
    )
    request = ExtractionLayoutRequirements(
        gap_policy=GapPolicy.PREVIOUS,
        selected_tracks=(1,),
        correction=SampleFrameOffset(47),
    )
    assert request.unresolved(layout) == ()

    layout = mixed_layout()
    layout = replace(
        layout,
        tracks=(
            layout.tracks[0],
            replace(layout.tracks[1], kind=TrackKind.DATA),
            replace(layout.tracks[2], kind=TrackKind.AUDIO),
        ),
    )
    assert request.unresolved(layout) == ()


def test_measured_hole_is_not_mistaken_for_an_unknown_pregap() -> None:
    layout = DiscLayout(
        "hole",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(100)),
            DiscTrack(2, SectorAddress(102), SectorAddress(150), pregap_known=False),
        ),
        SectorAddress(150),
    )
    request = ExtractionLayoutRequirements(
        gap_policy=GapPolicy.PREVIOUS,
        selected_tracks=(1,),
        correction=SampleFrameOffset(47),
    )
    assert request.unresolved(layout) == (2,)
    layout = replace(
        layout,
        tracks=(layout.tracks[0], replace(layout.tracks[1], pregap_known=True)),
    )
    assert request.unresolved(layout) == ()
