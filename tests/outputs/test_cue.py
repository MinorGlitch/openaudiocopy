"""CUE file positions and observed EAC noncompliant writer behavior."""

import json
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest
from support.builders import disc_layout
from support.outputs import image_drive, parse_cue

from openaudiocopy.application.cue_export import save_cue
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import (
    DiscLayout,
    DiscSession,
    DiscTrack,
    DriveInfo,
    TrackIndex,
    TrackKind,
)
from openaudiocopy.core.models.emphasis import DiscEmphasis
from openaudiocopy.core.models.output import CueMetadataSettings, OutputMode
from openaudiocopy.core.models.units import SampleFrameOffset, SectorAddress
from openaudiocopy.core.planning.plan import (
    ExtractionPlan,
    ExtractionSettings,
    make_plan,
)
from openaudiocopy.devices.virtual import GeneratedPcm, VirtualDrive
from openaudiocopy.outputs import publication
from openaudiocopy.outputs.cue import cue_bytes, render_cue
from openaudiocopy.outputs.publication import publish_files

FIXTURE = Path(__file__).parents[1] / "fixtures/cue/eac-noncompliant.json"


@pytest.mark.parametrize(
    "case", ["gaps-no-metadata", "gaps", "no-gaps", "first-pregap"]
)
def test_noncompliant_body_matches_fixed_cue_expectations(
    tmp_path: Path, case: str
) -> None:
    observed = json.loads(FIXTURE.read_text())["cases"][case]
    rows = observed["tracks"]
    tracks = []
    titles = {}
    performers = {}
    for index, (start, body_end, flags, extras) in enumerate(rows):
        gap_start = rows[index - 1][1] if index else start - observed["first_gap"]
        end = rows[index + 1][0] if index + 1 < len(rows) else body_end
        indices = [
            TrackIndex(number, SectorAddress(position))
            for number, position in enumerate(extras, 2)
        ]
        if gap_start < start:
            indices.insert(0, TrackIndex(0, SectorAddress(gap_start)))
        tracks.append(
            DiscTrack(
                number=index + 1,
                start=SectorAddress(start),
                end=SectorAddress(end),
                indices=tuple(indices),
                emphasis=DiscEmphasis(toc=bool(flags & 1)),
                copy_permitted=bool(flags & 2),
            )
        )
        titles[index + 1] = f'Title "{index + 1}"' if observed["metadata"] else ""
        performers[index + 1] = (
            f'Performer "{index + 1}"' if observed["metadata"] else ""
        )
    layout = DiscLayout(
        "original-writer-fixture", tuple(tracks), SectorAddress(rows[-1][1])
    )
    drive = VirtualDrive(layout, GeneratedPcm())
    # The cases without metadata were written with EAC's CD-Text option off.
    plan = make_plan(
        drive.info,
        layout,
        list(titles),
        titles,
        tmp_path,
        create_cue=True,
        cue_metadata=CueMetadataSettings(include_text=observed["metadata"]),
        performers=performers,
    )
    sheet = plan.output.cue_sheets[0]
    text = render_cue(sheet)
    # Use deterministic filenames for the expected CUE output.
    # Project only our filenames to them; compare every other body byte unchanged.
    body = text[text.index("FILE ") :]
    for file, name in zip(plan.output.files, observed["filenames"], strict=True):
        body = body.replace(f'FILE "{file.filename}" WAVE', f'FILE "{name}" WAVE')
    assert body == observed["output"]


def test_noncompliant_metadata_preserves_spaces_limits_bytes_and_quotes(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "X" * 100, 2: 'Two  "words"'},
        tmp_path,
        create_cue=True,
    )
    text = render_cue(plan.output.cue_sheets[0])
    assert 'TITLE "' + "X" * 77 + '..."\r\n' in text
    assert "TITLE \"Two  'words'\"" in text
    assert plan.tracks[0].title == "X" * 100


@pytest.mark.parametrize("policy", list(GapPolicy))
def test_gap_policy_cue_positions_reference_the_actual_files(
    tmp_path: Path, policy: GapPolicy
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "One  gap", 2: "Two"},
        tmp_path,
        ExtractionSettings(gap_policy=policy),
        create_cue=True,
    )
    sheet = plan.output.cue_sheets[0]
    text = render_cue(sheet)
    first, second = [file.filename for file in plan.output.files]
    if policy == GapPolicy.PREVIOUS:
        expected = [
            (1, 1, first, 0),
            (1, 2, first, 5),
            (2, 0, first, 10),
            (2, 1, second, 0),
            (2, 2, second, 5),
        ]
        assert "PREGAP 00:00:03" in text
        assert sheet.noncompliant
    elif policy == GapPolicy.NEXT:
        expected = [
            (1, 0, first, 0),
            (1, 1, first, 3),
            (1, 2, first, 8),
            (2, 0, second, 0),
            (2, 1, second, 2),
            (2, 2, second, 7),
        ]
        assert "PREGAP" not in text and not sheet.warnings
    else:
        expected = [
            (1, 1, first, 0),
            (1, 2, first, 5),
            (2, 1, second, 0),
            (2, 2, second, 5),
        ]
        assert "PREGAP 00:00:03" in text and "PREGAP 00:00:02" in text
        assert any("original audio" in warning for warning in sheet.warnings)
    assert parse_cue(text) == expected


def test_standalone_save_needs_no_audio_and_requires_explicit_replacement(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path, create_cue=True)
    sheet = plan.output.cue_sheets[0]
    destination = tmp_path / "Chosen name.cue"
    destination.write_text("Existing user CUE")

    with pytest.raises(FileExistsError):
        save_cue(sheet, destination, CancellationToken())
    assert destination.read_text() == "Existing user CUE"
    assert not list(tmp_path.glob(".openaudiocopy-cue-*"))

    assert (
        save_cue(sheet, destination, CancellationToken(), overwrite=True) == destination
    )
    assert destination.read_bytes() == cue_bytes(sheet)
    assert sorted(tmp_path.iterdir()) == [destination]


def test_standalone_save_does_not_inspect_unrelated_audio(tmp_path: Path) -> None:
    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path, create_cue=True)
    audio = tmp_path / plan.output.files[0].filename
    audio.write_bytes(b"Unfinished audio file")
    sheet = plan.output.cue_sheets[0]
    destination = save_cue(sheet, tmp_path / sheet.filename, CancellationToken())
    assert destination.read_bytes() == cue_bytes(sheet)
    assert audio.read_bytes() == b"Unfinished audio file"


def test_publication_rollback_preserves_existing_files(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.write_bytes(b"complete")
    first, second = tmp_path / "image.wav", tmp_path / "image.cue"
    second.write_bytes(b"user data")
    with pytest.raises(FileExistsError):
        publish_files(((source, first), (source, second)), CancellationToken())
    assert not first.exists() and second.read_bytes() == b"user data"


def test_cancel_between_image_and_cue_publication_rolls_back_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info, drive.layout, [1, 2], {}, tmp_path, output_mode=OutputMode.IMAGE
    )
    token = CancellationToken()
    original = publication.place

    def cancel_after_placing(source: Path, destination: Path) -> None:
        original(source, destination)
        token.cancel()

    monkeypatch.setattr(publication, "place", cancel_after_placing)
    result = ExtractionJob(plan, drive, token).run()
    assert result.phase == JobPhase.CANCELLED
    assert not list(tmp_path.rglob("*.wav")) and not list(tmp_path.rglob("*.cue"))
    assert not result.outputs


def test_standalone_cancel_before_export_writes_nothing(tmp_path: Path) -> None:
    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path, create_cue=True)
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        save_cue(plan.output.cue_sheets[0], tmp_path / "cancelled.cue", token)
    assert not list(tmp_path.iterdir())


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
        # Like EAC's, the first PREGAP counts from sector 0; the pregap before
        # it is left implicit and named in a warning.
        assert "PREGAP 00:00:03" not in text
        assert "the 3 pregap sectors before sector 0 are omitted" in text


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
                start=SectorAddress(450000),
                end=SectorAddress(450010),
                indices=(TrackIndex(0, SectorAddress(0)),),
            ),
        ),
        SectorAddress(450010),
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
    layout = disc_layout("metadata-controls", 0, 10)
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
