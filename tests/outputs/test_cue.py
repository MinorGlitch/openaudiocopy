"""CUE file positions and observed EAC noncompliant writer behavior."""

import json
from pathlib import Path

import pytest

from openaudiocopy.application.cue_export import save_cue
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex
from openaudiocopy.core.models.emphasis import DiscEmphasis
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import GeneratedPcm, VirtualDrive
from openaudiocopy.outputs import publication
from openaudiocopy.outputs.cue import render_cue
from openaudiocopy.outputs.publication import publish_files

from .helpers import image_drive, parse_cue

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
    plan = make_plan(
        drive.info,
        layout,
        list(titles),
        titles,
        tmp_path,
        create_cue=True,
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
    assert destination.read_bytes() == render_cue(sheet).encode()
    assert sorted(tmp_path.iterdir()) == [destination]


def test_standalone_save_does_not_inspect_unrelated_audio(tmp_path: Path) -> None:
    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path, create_cue=True)
    audio = tmp_path / plan.output.files[0].filename
    audio.write_bytes(b"Unfinished audio file")
    sheet = plan.output.cue_sheets[0]
    destination = save_cue(sheet, tmp_path / sheet.filename, CancellationToken())
    assert destination.read_bytes() == render_cue(sheet).encode()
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
