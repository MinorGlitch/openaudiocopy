"""The log and manifest are named as EAC names its log, not by job."""

from pathlib import Path

import pytest
from support.builders import plan_for
from support.extraction_jobs import run_extraction, saved_manifest
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.naming import NamingSettings
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.outputs.logfile import REPORT_SEPARATOR, read_report


@pytest.mark.parametrize(
    ("album", "name"),
    [
        (
            AlbumMetadata(title="Summer Collection", performer="Various"),
            "Various - Summer Collection",
        ),
        (AlbumMetadata(), "Unknown Artist - Unknown Title"),
        (AlbumMetadata(title="Only A Title"), "Unknown Artist - Only A Title"),
        # EAC's default replacements for characters a filename cannot hold.
        (
            AlbumMetadata(title="AC/DC: Live?", performer="AC/DC"),
            "AC,DC - AC,DC- Live",
        ),
        (
            AlbumMetadata(title='Say "<Yes>" * |No|', performer="A\\B"),
            "A-B - Say ''[Yes]'' x !No!",
        ),
    ],
    ids=["tagged", "untagged", "title-only", "unsafe-characters", "replacements"],
)
def test_tracks_are_logged_under_the_album_artist_and_title(
    tmp_path: Path, album: AlbumMetadata, name: str
) -> None:
    drive = image_drive()
    # The track template does not change the log's name.
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        album=album,
        naming=NamingSettings(track="%tracknr2% - %artist% - %title%"),
    )

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.log_path == tmp_path / f"{name}.log"
    assert (tmp_path / f"{name}.log").is_file()
    assert (tmp_path / f"{name}.json").is_file()


def test_replacing_spaces_also_joins_the_artist_and_album(tmp_path: Path) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        album=AlbumMetadata(title="Open Water", performer="The Ensemble"),
        naming=NamingSettings(replace_spaces=True),
    )

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.log_path == tmp_path / "The_Ensemble_-_Open_Water.log"


def test_an_existing_log_that_is_not_utf16_gets_a_numbered_neighbour(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = plan_for(drive, [1, 2], tmp_path)
    existing = tmp_path / plan.log_filename
    existing.write_bytes(b"A log someone saved as UTF-8\n")

    result = run_extraction(plan, drive, CancellationToken())

    # The rip is not failed over the old log, which stays untouched.
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert existing.read_bytes() == b"A log someone saved as UTF-8\n"
    numbered = tmp_path / f"{Path(plan.log_filename).stem} (1).log"
    assert result.log_path == numbered
    assert read_report(numbered).startswith("OpenAudioCopy ")
    assert result.unappendable_logs == (existing,)

    manifest = saved_manifest(result)["result"]
    assert manifest["unappendable_logs"] == [existing.name]
    assert manifest["logs"] == [{"path": numbered.name, "output": "wav"}]


def test_presets_of_one_folder_share_one_numbered_neighbour(tmp_path: Path) -> None:
    drive = image_drive()
    mp3 = OutputPreset(identifier="mp3", name="MP3", settings=Mp3Settings())
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(), mp3),
    )
    existing = tmp_path / plan.log_filename
    existing.write_bytes(b"A log someone saved as UTF-8\n")

    result = run_extraction(plan, drive, CancellationToken())

    # Both reports go into the one numbered log, the album's first.
    assert result.phase == JobPhase.COMPLETED, result.failure
    numbered = tmp_path / f"{Path(plan.log_filename).stem} (1).log"
    assert result.log_path == numbered
    assert [log.path for log in result.preset_logs] == [numbered]
    assert result.unappendable_logs == (existing,)
    assert not (tmp_path / f"{Path(plan.log_filename).stem} (2).log").exists()
    assert len(read_report(numbered).split(REPORT_SEPARATOR.replace("\r\n", "\n"))) == 2


def test_an_image_is_logged_under_its_own_name(tmp_path: Path) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        album=AlbumMetadata(title="Album", performer="Artist"),
        output_mode=OutputMode.IMAGE,
        naming=NamingSettings(image="Whole Disc"),
    )

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert [output.path.name for output in result.outputs] == ["Whole Disc.wav"]
    assert result.log_path == tmp_path / "Whole Disc.log"
    assert (tmp_path / "Whole Disc.json").is_file()


def test_no_folder_is_made_when_no_folder_template_is_set(tmp_path: Path) -> None:
    drive = image_drive()
    plan = plan_for(drive, [1, 2], tmp_path)

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.directory == tmp_path
    assert all(output.path.parent == tmp_path for output in result.outputs)
    # Nothing a rip leaves in the chosen folder carries a job's ID.
    visible = {
        path.name for path in tmp_path.iterdir() if not path.name.startswith(".")
    }
    assert not [name for name in visible if result.job_id in name]
    assert not [name for name in visible if name.startswith("OpenAudioCopy")]
