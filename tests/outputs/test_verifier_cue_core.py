"""Independent checks of CUE geometry, metadata and output-plan ownership."""

from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    DiscTrack,
    DriveInfo,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SampleFrameOffset, SectorAddress
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.outputs.cue import render_cue

from .helpers import parse_cue


def _plan(
    layout: DiscLayout,
    destination: Path,
    *,
    policy: GapPolicy = GapPolicy.PREVIOUS,
    mode: OutputMode = OutputMode.TRACKS,
    offset: int = 0,
) -> ExtractionPlan:
    return make_plan(
        DriveInfo("cue-verifier", "Synthetic geometry", True),
        layout,
        [track.number for track in layout.tracks if track.kind == TrackKind.AUDIO],
        {},
        destination,
        ExtractionSettings(
            gap_policy=policy,
            read_offset_frames=SampleFrameOffset(offset),
        ),
        output_mode=mode,
        create_cue=True,
    )


def _negative_pregap_layout() -> DiscLayout:
    return DiscLayout(
        "negative-pregap-and-subindices",
        (
            DiscTrack(
                number=1,
                start=SectorAddress(0),
                end=SectorAddress(12),
                indices=(
                    TrackIndex(0, SectorAddress(-3)),
                    TrackIndex(2, SectorAddress(4)),
                    TrackIndex(3, SectorAddress(7)),
                ),
            ),
            DiscTrack(
                number=2,
                start=SectorAddress(12),
                end=SectorAddress(24),
                indices=(
                    TrackIndex(0, SectorAddress(10)),
                    TrackIndex(2, SectorAddress(16)),
                ),
            ),
        ),
        SectorAddress(24),
    )


@pytest.mark.parametrize("offset", [-599, 0, 599])
def test_image_indices_are_output_positions_with_negative_pregap(
    tmp_path: Path, offset: int
) -> None:
    plan = _plan(
        _negative_pregap_layout(),
        tmp_path,
        mode=OutputMode.IMAGE,
        offset=offset,
    )
    file = plan.output.files[0]
    assert file.frames == 27 * 588
    assert parse_cue(render_cue(plan.output.cue_sheets[0])) == [
        (1, 0, file.filename, 0),
        (1, 1, file.filename, 3),
        (1, 2, file.filename, 7),
        (1, 3, file.filename, 10),
        (2, 0, file.filename, 13),
        (2, 1, file.filename, 15),
        (2, 2, file.filename, 19),
    ]
    assert [(span.file_start, span.file_range.end) for span in file.spans] == [
        (0, 13 * 588),
        (13 * 588, 27 * 588),
    ]


@pytest.mark.parametrize("policy", list(GapPolicy))
def test_negative_pregap_track_files_preserve_gap_policy_positions(
    tmp_path: Path, policy: GapPolicy
) -> None:
    plan = _plan(_negative_pregap_layout(), tmp_path, policy=policy)
    first, second = plan.output.files
    text = render_cue(plan.output.cue_sheets[0])
    if policy == GapPolicy.NEXT:
        assert [first.frames, second.frames] == [13 * 588, 14 * 588]
        assert parse_cue(text) == [
            (1, 0, first.filename, 0),
            (1, 1, first.filename, 3),
            (1, 2, first.filename, 7),
            (1, 3, first.filename, 10),
            (2, 0, second.filename, 0),
            (2, 1, second.filename, 2),
            (2, 2, second.filename, 6),
        ]
        assert "PREGAP" not in text
    else:
        expected = [
            (1, 1, first.filename, 0),
            (1, 2, first.filename, 4),
            (1, 3, first.filename, 7),
        ]
        if policy == GapPolicy.PREVIOUS:
            expected.append((2, 0, first.filename, 10))
            assert first.frames == 12 * 588
        else:
            assert first.frames == 10 * 588
            assert "PREGAP 00:00:02" in text
        expected.extend([(2, 1, second.filename, 0), (2, 2, second.filename, 4)])
        assert parse_cue(text) == expected
        assert "PREGAP 00:00:03" in text


def test_data_session_and_declared_hole_each_break_image_continuity(
    tmp_path: Path,
) -> None:
    layout = DiscLayout(
        "data-session-hole",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(10)),
            DiscTrack(
                number=2,
                start=SectorAddress(10),
                end=SectorAddress(20),
                kind=TrackKind.DATA,
                indices=(TrackIndex(0, SectorAddress(8)),),
            ),
            DiscTrack(
                number=3,
                start=SectorAddress(30),
                end=SectorAddress(40),
                indices=(
                    TrackIndex(0, SectorAddress(28)),
                    TrackIndex(2, SectorAddress(35)),
                ),
            ),
            DiscTrack(
                number=4,
                start=SectorAddress(50),
                end=SectorAddress(60),
                indices=(TrackIndex(0, SectorAddress(48)),),
            ),
        ),
        SectorAddress(60),
        sessions=(
            DiscSession(1, 1, 2, SectorAddress(20)),
            DiscSession(2, 3, 4, SectorAddress(60)),
        ),
    )
    plan = _plan(layout, tmp_path, mode=OutputMode.IMAGE)
    assert len(plan.output.files) == len(plan.output.cue_sheets) == 3
    assert [file.frames for file in plan.output.files] == [8 * 588, 12 * 588, 12 * 588]
    assert [file.session_number for file in plan.output.files] == [1, 2, 2]
    assert [
        tuple(track.number for track in sheet.tracks)
        for sheet in plan.output.cue_sheets
    ] == [
        (1,),
        (3,),
        (4,),
    ]
    first, second, third = plan.output.files
    indices = [parse_cue(render_cue(sheet)) for sheet in plan.output.cue_sheets]
    assert indices == [
        [(1, 1, first.filename, 0)],
        [
            (3, 0, second.filename, 0),
            (3, 1, second.filename, 2),
            (3, 2, second.filename, 7),
        ],
        [(4, 0, third.filename, 0), (4, 1, third.filename, 2)],
    ]
    assert all(sheet.warnings for sheet in plan.output.cue_sheets)


@pytest.mark.parametrize("policy", list(GapPolicy))
@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
@pytest.mark.parametrize("higher_index", [15, 18])
def test_higher_index_cannot_follow_next_tracks_pregap(
    tmp_path: Path,
    policy: GapPolicy,
    mode: OutputMode,
    higher_index: int,
) -> None:
    with pytest.raises(ValueError):
        layout = DiscLayout(
            "contradictory-index-geometry",
            (
                DiscTrack(
                    number=1,
                    start=SectorAddress(0),
                    end=SectorAddress(20),
                    indices=(TrackIndex(2, SectorAddress(higher_index)),),
                ),
                DiscTrack(
                    number=2,
                    start=SectorAddress(20),
                    end=SectorAddress(40),
                    indices=(TrackIndex(0, SectorAddress(15)),),
                ),
            ),
            SectorAddress(40),
        )
        _plan(layout, tmp_path, policy=policy, mode=mode)


def test_clipped_pregap_cannot_silently_shorten_the_cue_gap(tmp_path: Path) -> None:
    layout = DiscLayout(
        "partly-exported-pregap",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(10)),
            DiscTrack(
                number=2,
                start=SectorAddress(15),
                end=SectorAddress(25),
                indices=(TrackIndex(0, SectorAddress(8)),),
            ),
        ),
        SectorAddress(25),
    )
    # Appending only [8,10) to the first WAV cannot represent a seven-sector
    # pregap. Silently omitting [10,15) changes the reconstructed disc layout.
    with pytest.raises(ValueError):
        _plan(layout, tmp_path)


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_unrepresentable_cue_index_time_is_rejected_before_extraction(
    tmp_path: Path, mode: OutputMode
) -> None:
    layout = DiscLayout(
        "index-beyond-cue-time",
        (
            DiscTrack(
                number=1,
                start=SectorAddress(0),
                end=SectorAddress(450001),
                indices=(TrackIndex(2, SectorAddress(450000)),),
            ),
        ),
        SectorAddress(450001),
    )
    with pytest.raises(ValueError):
        _plan(layout, tmp_path, mode=mode)


def test_unrepresentable_cue_pregap_time_is_rejected_before_extraction(
    tmp_path: Path,
) -> None:
    layout = DiscLayout(
        "pregap-beyond-cue-time",
        (
            DiscTrack(
                number=1,
                start=SectorAddress(0),
                end=SectorAddress(10),
                indices=(TrackIndex(0, SectorAddress(-450000)),),
            ),
        ),
        SectorAddress(10),
    )
    with pytest.raises(ValueError):
        _plan(layout, tmp_path)


@pytest.mark.parametrize("policy", list(GapPolicy))
@pytest.mark.parametrize("known_gaps,known_indices", [(False, True), (True, False)])
def test_cue_never_guesses_undiscovered_boundaries(
    tmp_path: Path, policy: GapPolicy, known_gaps: bool, known_indices: bool
) -> None:
    layout = DiscLayout(
        "incomplete-discovery",
        (
            DiscTrack(
                number=1,
                start=SectorAddress(0),
                end=SectorAddress(10),
                pregap_known=known_gaps,
                indices_complete=known_indices,
            ),
        ),
        SectorAddress(10),
    )
    with pytest.raises(ValueError):
        _plan(layout, tmp_path, policy=policy)


def test_image_planning_does_not_mutate_track_plan_or_requested_settings(
    tmp_path: Path,
) -> None:
    track_plan = _plan(_negative_pregap_layout(), tmp_path)
    original_output = track_plan.output
    image_plan = replace(
        track_plan,
        output_mode=OutputMode.IMAGE,
        settings=replace(track_plan.settings, gap_policy=GapPolicy.NEXT),
        tracks=_plan(track_plan.layout, tmp_path, mode=OutputMode.IMAGE).tracks,
    )
    assert image_plan.output != original_output
    assert track_plan.output is original_output
    assert track_plan.settings.gap_policy == GapPolicy.PREVIOUS
    with pytest.raises(FrozenInstanceError):
        # Exercise runtime immutability without a forbidden static assignment.
        setattr(original_output.files[0].spans[0], "file_start", 1)  # noqa: B010


def test_noncompliant_utf8_metadata_cannot_inject_commands(tmp_path: Path) -> None:
    layout = DiscLayout(
        "metadata-controls",
        (DiscTrack(1, SectorAddress(0), SectorAddress(10)),),
        SectorAddress(10),
    )
    title = "Å" * 50 + '\r\nFILE "bad.wav" WAVE'
    plan = make_plan(
        DriveInfo("cue-verifier", "Synthetic geometry", True),
        layout,
        [1],
        {1: title},
        tmp_path,
        create_cue=True,
    )
    text = render_cue(plan.output.cue_sheets[0])
    title_line = next(
        line for line in text.splitlines() if line.startswith("    TITLE ")
    )
    exported_title = title_line[len('    TITLE "') : -1]
    assert len(exported_title.encode("utf-8")) <= 80
    assert exported_title.endswith("...")
    assert "�" not in text
    assert len([line for line in text.splitlines() if line.startswith("FILE ")]) == 1
    assert text.count("\n") == text.count("\r\n")
    assert plan.tracks[0].title == title
    assert parse_cue(text) == [(1, 1, plan.output.files[0].filename, 0)]
