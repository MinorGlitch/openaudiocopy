"""Only geometry that bounds audio or appears in its CUE can block output."""

from dataclasses import replace

import pytest
from support.subchannel import example, track

from openaudiocopy.core.layout.requirements import unresolved_audio_layout
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscLayout, DiscSession
from openaudiocopy.core.models.units import SectorAddress


def test_ordinary_gap_ownership_does_not_require_higher_indices() -> None:
    layout = example()
    layout = replace(
        layout,
        tracks=tuple(replace(t, indices_complete=False) for t in layout.tracks),
    )
    assert unresolved_audio_layout(layout, include_indices=False) == ()
    assert unresolved_audio_layout(layout, include_indices=True) == (1, 2)


def test_same_session_data_pregap_is_required_to_bound_audio() -> None:
    audio = track(1, 0, 100, (1, 0))
    data = replace(track(2, 100, 200, (1, 100), data=True), pregap_known=False)
    layout = DiscLayout("mixed", (audio, data), SectorAddress(200))
    assert unresolved_audio_layout(layout, include_indices=True) == (2,)
    assert unresolved_audio_layout(layout, include_indices=False) == (2,)


def test_later_data_session_cannot_block_complete_audio_session() -> None:
    audio = track(1, 0, 100, (1, 0))
    data = replace(
        track(2, 11500, 12000, (1, 11500), data=True),
        pregap_known=False,
        indices_complete=False,
    )
    layout = DiscLayout(
        "extra",
        (audio, data),
        SectorAddress(12000),
        sessions=(
            DiscSession(1, 1, 1, SectorAddress(100)),
            DiscSession(2, 2, 2, SectorAddress(12000)),
        ),
    )
    assert unresolved_audio_layout(layout, include_indices=True) == ()


@pytest.mark.parametrize(
    ("policy", "selected", "expected"),
    [
        (GapPolicy.PREVIOUS, (1,), ()),
        (GapPolicy.PREVIOUS, (2,), (3,)),
        (GapPolicy.PREVIOUS, None, (3,)),
        (GapPolicy.NEXT, (1,), (1, 2)),
        (GapPolicy.NEXT, (2,), (2, 3)),
        (GapPolicy.NEXT, None, (1, 2, 3)),
        (GapPolicy.LEAVE_OUT, (1,), (2,)),
        (GapPolicy.LEAVE_OUT, (2,), (3,)),
        (GapPolicy.LEAVE_OUT, None, (2, 3)),
        (None, (1,), (1, 2)),
        (None, (2,), (2, 3)),
        (None, None, (1, 2, 3)),
    ],
)
def test_selected_audio_retains_only_its_own_boundary_dependencies(
    policy: GapPolicy | None,
    selected: tuple[int, ...] | None,
    expected: tuple[int, ...],
) -> None:
    layout = DiscLayout(
        "selected-boundaries",
        tuple(
            replace(t, pregap_known=False)
            for t in (
                track(1, 0, 100, (1, 0)),
                track(2, 100, 200, (1, 100)),
                track(3, 200, 300, (1, 200), data=True),
            )
        ),
        SectorAddress(300),
    )
    assert (
        unresolved_audio_layout(
            layout,
            include_indices=False,
            gap_policy=policy,
            selected_tracks=selected,
        )
        == expected
    )


def test_higher_indices_are_needed_only_for_selected_tracks() -> None:
    layout = example()
    layout = replace(
        layout,
        tracks=tuple(replace(t, indices_complete=False) for t in layout.tracks),
    )
    assert unresolved_audio_layout(
        layout,
        include_indices=True,
        selected_tracks=(1,),
    ) == (1,)
    assert (
        unresolved_audio_layout(
            layout,
            include_indices=True,
            selected_tracks=(),
        )
        == ()
    )
