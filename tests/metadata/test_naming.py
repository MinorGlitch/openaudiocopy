"""Portable output paths shared by WAV, FLAC and CUE planning."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.outputs import image_drive, parse_cue

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackKind
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.naming import NamingMetadata, NamingSettings
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.naming import component
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.naming import naming_settings


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("NUL.txt", "_NUL.txt"),
        ("COM1", "_COM1"),
        ("a/b\\c:d", "a_b_c_d"),
        ("..", "Untitled"),
        ("Cafe\u0301", "Café"),
    ],
)
def test_components_are_portable(title: str, expected: str) -> None:
    assert component(title) == expected


@pytest.mark.parametrize(
    "folder",
    [
        "../elsewhere",
        "/absolute",
        "C:\\escape",
        "one//two",
        "a/b/c/d/e/f/g/h/i",
        "%missing%",
    ],
)
def test_bad_folder_templates_fail_before_creating_files(
    tmp_path: Path, folder: str
) -> None:
    drive = image_drive()
    with pytest.raises(ValueError):
        make_plan(
            drive.info,
            drive.layout,
            [1, 2],
            {},
            tmp_path,
            naming=NamingSettings(folder=folder),
        )
    assert not list(tmp_path.iterdir())


def test_template_collisions_are_rejected_after_portable_normalization(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    for titles in (
        {1: "Same", 2: "same"},
        # EAC's replacements: ":" becomes "-".
        {1: "a:b", 2: "a-b"},
        {1: "x" * 300 + "a", 2: "x" * 300 + "b"},
    ):
        with pytest.raises(ValueError, match="unique"):
            make_plan(
                drive.info,
                drive.layout,
                [1, 2],
                titles,
                tmp_path,
                naming=NamingSettings(track="%title%"),
            )


def test_mixed_mode_folder_and_filename_use_same_audio_count(tmp_path: Path) -> None:
    drive = image_drive()
    layout = DiscLayout(
        media_id="mixed",
        tracks=(
            DiscTrack(1, SectorAddress(0), SectorAddress(10)),
            DiscTrack(2, SectorAddress(10), SectorAddress(20)),
            DiscTrack(3, SectorAddress(20), SectorAddress(30), kind=TrackKind.DATA),
        ),
        lead_out=SectorAddress(30),
    )
    plan = make_plan(
        drive.info,
        layout,
        [1, 2],
        {},
        tmp_path,
        naming=NamingSettings(
            folder="%numtracks% tracks", track="%tracknr2% of %numtracks%"
        ),
    )
    assert plan.output_directory.name == "2 tracks"
    assert [f.filename for f in plan.output.files] == ["01 of 2.wav", "02 of 2.wav"]


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_named_outputs_share_cue_references_and_tag_numbering(
    tmp_path: Path, mode: OutputMode
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "One", 2: "Two"},
        tmp_path,
        output_mode=mode,
        create_cue=True,
        encodings=(OutputPreset(),),
        keep_wave=True,
        album=AlbumMetadata(title="Album/Name", performer="Artist"),
        naming=NamingSettings(
            folder="%albumartist%/%albumtitle%",
            track="%tracknr2% - %title%",
            image="%albumtitle%",
            cue="%albumtitle%",
        ),
        naming_metadata=NamingMetadata(first_track=7),
        tags=AudioTags(values=(("GENRE", "Jazz"), ("GENRE", "Fusion"))),
        track_tags={1: (("MUSICBRAINZ_TRACKID", "recording-one"),)},
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.directory == tmp_path / "Artist" / "Album,Name"
    for cue in result.cue_sheets:
        for _track, _index, filename, _position in parse_cue(cue.read_text()):
            assert (cue.parent / filename).is_file()
    encoded = next(f for f in result.outputs if f.path.suffix == ".flac")
    tags = read_metadata(encoded.path).tags
    if mode == OutputMode.TRACKS:
        assert encoded.path.name == "07 - One.flac"
        assert ("TRACKNUMBER", "7") in tags
        assert ("MUSICBRAINZ_TRACKID", "recording-one") in tags
    assert tuple(pair for pair in tags if pair[0] == "GENRE") == (
        ("GENRE", "Jazz"),
        ("GENRE", "Fusion"),
    )
    assert result.directory is not None
    before = {p: p.read_bytes() for p in result.directory.rglob("*") if p.is_file()}
    repeated = ExtractionJob(
        replace(plan, job_id="a" * 32), drive, CancellationToken()
    ).run()
    assert repeated.phase == JobPhase.FAILED
    assert all(path.read_bytes() == value for path, value in before.items())


def test_naming_preferences_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "current.cfg"
    prefs = Preferences(path)
    prefs.update(
        {
            "naming/folder": "%albumartist%/%albumtitle%",
            "naming/scheme": "%tracknr3% - %title%",
            "naming/image": "%albumtitle%",
            "naming/cue": "%albumtitle%",
        }
    )
    assert naming_settings(Preferences(path).snapshot) == naming_settings(
        prefs.snapshot
    )
