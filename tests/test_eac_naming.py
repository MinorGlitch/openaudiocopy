"""Imported EAC naming reaches native profiles and the extraction planner."""

from pathlib import Path

import pytest
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.output import AlbumMetadata
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.importing.eac.profile_reader import WireField
from openaudiocopy.importing.eac.profiles import map_fields
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.naming import naming_settings


def text_field(name: str, value: str) -> WireField:
    return WireField(name, (value + "\0").encode("utf-16-le"), True)


@pytest.mark.parametrize("separator", ["\\", "/"])
@pytest.mark.parametrize("compilation", [False, True])
def test_imported_directories_survive_profile_reload_and_extract(
    tmp_path: Path, separator: str, compilation: bool
) -> None:
    result = map_fields(
        (
            text_field(
                "FileNamingConvention",
                separator.join(
                    (
                        "%albumartist%",
                        "%albumtitle%",
                        "%tracknr2% - %title%",
                    )
                ),
            ),
            text_field(
                "VariousFileNamingConvention",
                separator.join(
                    (
                        "Compilations",
                        "%albumtitle%",
                        "%tracknr2% - %title%",
                    )
                ),
            ),
            WireField("UseVariousFileNamingConvention", b"\x01"),
        )
    )
    assert not result.notes
    path = tmp_path / "current.cfg"
    preferences = Preferences(path)
    preferences.update(dict(result.settings.values))
    naming = naming_settings(Preferences(path).snapshot, various_artists=compilation)
    assert naming.track == "%tracknr2% - %title%"
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "One", 2: "Two"},
        tmp_path,
        album=AlbumMetadata(title="Album", performer="Artist"),
        naming=naming,
    )
    extracted = ExtractionJob(plan, drive, CancellationToken()).run()
    assert extracted.phase == JobPhase.COMPLETED, extracted.failure
    folder = tmp_path / ("Compilations" if compilation else "Artist") / "Album"
    assert extracted.directory == folder
    assert (folder / "01 - One.wav").is_file()
    assert (folder / "02 - Two.wav").is_file()


def test_various_artists_can_explicitly_use_no_album_folder() -> None:
    result = map_fields(
        (
            text_field("FileNamingConvention", r"%albumtitle%\%title%"),
            text_field("VariousFileNamingConvention", "%title%"),
            WireField("UseVariousFileNamingConvention", b"\x01"),
        )
    )
    assert naming_settings(result.settings).folder == "%albumtitle%"
    assert naming_settings(result.settings, various_artists=True).folder == ""


@pytest.mark.parametrize(
    "scheme",
    [
        r"C:\Music\%title%",
        r"C:%title%",
        r"\\server\music\%title%",
        r"..\%title%",
        r"%albumtitle%\..\%title%",
        "%albumtitle%\\",
        r"%unsupported%\%title%",
        r"%albumtitle%\%unknown%",
    ],
)
def test_unsupported_imported_paths_are_reported_and_not_installed(scheme: str) -> None:
    result = map_fields((text_field("FileNamingConvention", scheme),))
    assert "naming/scheme" not in result.settings.values
    assert "naming/folder" not in result.settings.values
    assert len(result.notes) == 1
    assert result.notes[0].field == "FileNamingConvention"
