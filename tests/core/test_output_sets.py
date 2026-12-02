"""Planned output sets: their folders and the paths two of them may not share."""

from pathlib import Path

import pytest
from support.outputs import image_drive

from openaudiocopy.core.models.encoding import (
    Mp3Settings,
    OutputPreset,
    WaveSettings,
)
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.planning.plan import ExtractionPlan, make_plan

MP3 = OutputPreset(identifier="mp3", name="MP3", settings=Mp3Settings())
ALBUM_FOLDERS = NamingSettings(folder="%albumartist%/%albumtitle%")


def _plan(
    tmp_path: Path,
    encodings: tuple[OutputPreset, ...],
    *,
    keep_wave: bool = False,
    naming: NamingSettings = ALBUM_FOLDERS,
    operation: ExtractionOperation = ExtractionOperation.COPY,
) -> ExtractionPlan:
    drive = image_drive()
    return make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        album=AlbumMetadata("Second Album", "An Artist"),
        encodings=encodings,
        keep_wave=keep_wave,
        naming=naming,
        operation=operation,
    )


def test_the_first_preset_ignores_its_folder_and_others_render_theirs(
    tmp_path: Path,
) -> None:
    first = OutputPreset(folder="Ignored")
    copies = OutputPreset(identifier="copies", folder="")
    portable = OutputPreset(
        identifier="portable",
        name="Portable",
        settings=Mp3Settings(),
        folder="Portable/%albumartist%/%albumtitle%",
    )
    naming = NamingSettings(folder="%albumartist%/%albumtitle%", replace_spaces=True)
    plan = _plan(
        tmp_path, (first, MP3, copies, portable), keep_wave=True, naming=naming
    )

    album = ("An_Artist", "Second_Album")
    assert [(item.identifier, item.folder) for item in plan.output_sets] == [
        ("wav", album),
        ("flac", album),
        ("mp3", album),
        ("copies", ()),
        ("portable", ("Portable", *album)),
    ]
    assert plan.output_directory == tmp_path.joinpath(*album)


def test_an_invalid_preset_folder_template_stops_planning(tmp_path: Path) -> None:
    broken = OutputPreset(identifier="broken", settings=Mp3Settings(), folder="../Up")

    with pytest.raises(ValueError, match="relative path"):
        _plan(tmp_path, (OutputPreset(), broken))


@pytest.mark.parametrize(
    ("encodings", "keep_wave", "message"),
    [
        (
            (OutputPreset(), OutputPreset(identifier="fast", name="Fast")),
            False,
            "The output preset “FLAC” and the output preset “Fast” would both "
            "write “An Artist/Second Album/01 - Track 01.flac”. Give “Fast” its "
            "own folder template",
        ),
        (
            (OutputPreset(identifier="wave", name="WAV", settings=WaveSettings()),),
            True,
            "The kept WAV files and the output preset “WAV” would both write",
        ),
        (
            (
                OutputPreset(),
                OutputPreset(identifier="wave", name="WAV", settings=WaveSettings()),
            ),
            True,
            "Give “WAV” its own folder template",
        ),
        (
            (
                OutputPreset(),
                OutputPreset(identifier="one", folder="Copies"),
                OutputPreset(identifier="two", name="Two", folder="copies"),
            ),
            False,
            "would both write “copies/01 - Track 01.flac”",
        ),
    ],
)
def test_output_sets_writing_one_path_are_refused(
    tmp_path: Path,
    encodings: tuple[OutputPreset, ...],
    keep_wave: bool,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        _plan(tmp_path, encodings, keep_wave=keep_wave)


def test_a_test_writes_nothing_and_needs_no_folders(tmp_path: Path) -> None:
    plan = _plan(tmp_path, (), operation=ExtractionOperation.TEST)

    assert plan.planned_files() == ()
