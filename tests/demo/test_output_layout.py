"""Where a virtual rip's files, logs, CUE sheets and playlists go, as in EAC.

The first preset writes beside the WAV files, in the album folder. Each
additional preset writes there too, or in its own folder template; presets of
one folder share its log, CUE sheet and playlist. Every rip runs in the virtual
workspace through the application's task catalog.
"""

import sys
from pathlib import Path

import pytest
from support.extraction_jobs import saved_manifest
from support.virtual_rips import REFERENCE_RANGE, VirtualRip, virtual_rip

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import (
    FlacSettings,
    Mp3Settings,
    OutputPreset,
    WaveSettings,
)
from openaudiocopy.core.models.naming import DEFAULT_NAMING, NamingSettings
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.outputs.log_checksum import append_checksum
from openaudiocopy.outputs.logfile import REPORT_SEPARATOR, read_report

ALBUM = album_by_key("quick")
ARTIST = "The Example Ensemble"
LOG = f"{ARTIST} - {ALBUM.title}.log"
MANIFEST = f"{ARTIST} - {ALBUM.title}.json"
SHEET = f"{ALBUM.title}.cue"
PLAYLIST = f"{ALBUM.title}.m3u8"
TRACKS = [
    f"{track.number:02d} Track {track.number:02d}" for track in ALBUM.layout.tracks
]
SEPARATOR = REPORT_SEPARATOR.replace("\r\n", "\n")

FLAC = OutputPreset()
MP3 = OutputPreset(identifier="mp3", name="MP3", settings=Mp3Settings())


def _rip(
    tmp_path: Path,
    encodings: tuple[OutputPreset, ...],
    *,
    keep_wave: bool = False,
    create_cue: bool = True,
    output_mode: OutputMode = OutputMode.TRACKS,
    naming: NamingSettings = DEFAULT_NAMING,
) -> VirtualRip:
    rip = virtual_rip(
        tmp_path,
        ALBUM,
        Scenario.CLEAN,
        encodings=encodings,
        keep_wave=keep_wave,
        create_cue=create_cue,
        playlist=PlaylistSettings(enabled=True),
        output_mode=output_mode,
        selection=REFERENCE_RANGE if output_mode == OutputMode.RANGE else None,
        naming=naming,
    )
    assert rip.result.phase == JobPhase.COMPLETED, rip.result.failure
    return rip


def _files(rip: VirtualRip) -> set[str]:
    """Every published file, relative to the chosen output folder.

    The tests' extraction catalog, in a hidden folder, is left out.
    """
    root = rip.plan.destination
    paths = (path.relative_to(root) for path in root.rglob("*") if path.is_file())
    return {
        path.as_posix()
        for path in paths
        if not any(part.startswith(".") for part in path.parts)
    }


def _reports(path: Path) -> list[str]:
    """A log's reports, each checked against its own EAC log checksum."""
    reports = read_report(path).split(SEPARATOR)
    for report in reports:
        unsigned, marker, _ = report.rpartition("\n==== Log checksum ")
        assert marker, "Each report ends with its own checksum"
        assert report == append_checksum(unsigned)
    return reports


def _filenames(report: str) -> set[str]:
    return {
        line.removeprefix("     Filename ")
        for line in report.splitlines()
        if line.startswith("     Filename ")
    }


def _facts(report: str) -> list[str]:
    """A report's EAC lines other than those of its own files and encoder."""
    body = report.split("\n---- OpenAudioCopy\n")[0]
    own = ("Filename", "Add ID3 tag", "Command line compressor", "Additional command")
    return [line for line in body.splitlines()[4:] if not line.strip().startswith(own)]


def _sheet_files(path: Path) -> list[str]:
    return [
        line.split('"')[1]
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.startswith("FILE ")
    ]


def _playlist_files(path: Path) -> list[str]:
    return [
        line.removeprefix("./")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]


def test_one_preset_writes_its_log_sheet_and_playlist_beside_its_files(
    tmp_path: Path,
) -> None:
    rip = _rip(tmp_path, (FLAC,))

    assert _files(rip) == {
        *(name + ".flac" for name in TRACKS),
        LOG,
        MANIFEST,
        SHEET,
        PLAYLIST,
    }
    (report,) = _reports(rip.plan.destination / LOG)
    assert _filenames(report) == {name + ".flac" for name in TRACKS}
    assert _sheet_files(rip.plan.destination / SHEET) == [
        name + ".flac" for name in TRACKS
    ]


def test_kept_wav_files_lie_beside_the_first_presets_and_share_its_log(
    tmp_path: Path,
) -> None:
    rip = _rip(tmp_path, (FLAC,), keep_wave=True)
    root = rip.plan.destination

    # The WAV files have no log, sheet or playlist of their own.
    assert _files(rip) == {
        *(name + ".wav" for name in TRACKS),
        *(name + ".flac" for name in TRACKS),
        LOG,
        MANIFEST,
        SHEET,
        PLAYLIST,
    }
    (report,) = _reports(root / LOG)
    assert _filenames(report) == {name + ".flac" for name in TRACKS}
    assert _sheet_files(root / SHEET) == [name + ".flac" for name in TRACKS]
    assert _playlist_files(root / PLAYLIST) == [name + ".flac" for name in TRACKS]

    manifest = saved_manifest(rip.result)
    assert manifest["plan"]["output_sets"] == [
        {"output": "wav", "folder": ""},
        {"output": "flac", "folder": ""},
    ]
    assert manifest["result"]["logs"] == [{"path": LOG, "output": "flac"}]


def test_presets_of_one_folder_append_their_reports_to_its_log(
    tmp_path: Path,
) -> None:
    rip = _rip(tmp_path, (FLAC, MP3))
    root = rip.plan.destination

    # One log, sheet and playlist: the MP3 report follows the FLAC report,
    # after EAC's separator, and has its own checksum.
    assert _files(rip) == {
        *(name + ".flac" for name in TRACKS),
        *(name + ".mp3" for name in TRACKS),
        LOG,
        MANIFEST,
        SHEET,
        PLAYLIST,
    }
    data = (root / LOG).read_bytes()
    assert data.count(REPORT_SEPARATOR.encode("utf-16-le")) == 1
    first, second = _reports(root / LOG)
    assert _filenames(first) == {name + ".flac" for name in TRACKS}
    assert _filenames(second) == {name + ".mp3" for name in TRACKS}
    assert _facts(first) == _facts(second)
    assert _sheet_files(root / SHEET) == [name + ".flac" for name in TRACKS]
    assert [log.path for log in rip.result.preset_logs] == [root / LOG]
    assert saved_manifest(rip.result)["result"]["logs"] == [
        {"path": LOG, "output": "flac"},
        {"path": LOG, "output": "mp3"},
    ]


@pytest.mark.parametrize(
    ("encodings", "keep_wave", "advice"),
    [
        (
            (FLAC, OutputPreset(identifier="best", name="FLAC best")),
            False,
            "Give “FLAC best” its own folder template",
        ),
        (
            (OutputPreset(identifier="wave", name="WAV", settings=WaveSettings()),),
            True,
            "turn off keeping WAV files",
        ),
    ],
)
def test_two_output_sets_writing_one_file_are_refused_before_reading(
    tmp_path: Path,
    encodings: tuple[OutputPreset, ...],
    keep_wave: bool,
    advice: str,
) -> None:
    with pytest.raises(ValueError, match="would both write") as refusal:
        virtual_rip(
            tmp_path,
            ALBUM,
            Scenario.CLEAN,
            encodings=encodings,
            keep_wave=keep_wave,
        )

    assert advice in str(refusal.value)
    assert not any((tmp_path / "output").iterdir())


@pytest.mark.xfail(
    sys.platform == "win32",
    reason="LAME cannot open its files at the depth of Windows' temporary folders "
    "on CI, where these paths exceed 260 characters",
    strict=False,
)
def test_an_additional_preset_in_its_own_folder_has_its_own_log_and_sheet(
    tmp_path: Path,
) -> None:
    mp3 = OutputPreset(
        identifier="mp3",
        name="MP3",
        settings=Mp3Settings(),
        folder="MP3/%albumartist%/%albumtitle%",
    )
    rip = _rip(
        tmp_path,
        (FLAC, mp3),
        naming=NamingSettings(folder="%albumartist%/%albumtitle%"),
    )
    album = f"{ARTIST}/{ALBUM.title}"
    other = f"MP3/{ARTIST}/{ALBUM.title}"

    # The manifest stays in the album folder and records both logs.
    assert _files(rip) == {
        *(f"{album}/{name}.flac" for name in TRACKS),
        f"{album}/{LOG}",
        f"{album}/{MANIFEST}",
        f"{album}/{SHEET}",
        f"{album}/{PLAYLIST}",
        *(f"{other}/{name}.mp3" for name in TRACKS),
        f"{other}/{LOG}",
        f"{other}/{SHEET}",
        f"{other}/{PLAYLIST}",
    }
    root = rip.plan.destination
    (album_report,) = _reports(root / album / LOG)
    (mp3_report,) = _reports(root / other / LOG)
    assert _filenames(album_report) == {name + ".flac" for name in TRACKS}
    assert _filenames(mp3_report) == {name + ".mp3" for name in TRACKS}
    assert _sheet_files(root / other / SHEET) == [name + ".mp3" for name in TRACKS]
    assert _playlist_files(root / other / PLAYLIST) == [
        name + ".mp3" for name in TRACKS
    ]

    manifest = saved_manifest(rip.result)
    assert manifest["plan"]["output_sets"] == [
        {"output": "flac", "folder": album},
        {"output": "mp3", "folder": other},
    ]
    assert manifest["result"]["logs"] == [
        {"path": LOG, "output": "flac"},
        # Private report paths name a file outside the album folder only.
        {"path": LOG, "output": "mp3"},
    ]


def test_an_image_shares_its_folder_log_and_sheet_with_every_preset(
    tmp_path: Path,
) -> None:
    rip = _rip(
        tmp_path,
        (FLAC, MP3),
        keep_wave=True,
        output_mode=OutputMode.IMAGE,
    )
    root = rip.plan.destination
    image = "Audio image"

    assert _files(rip) == {
        f"{image}.wav",
        f"{image}.flac",
        f"{image}.mp3",
        f"{image}.cue",
        f"{image}.log",
        f"{image}.json",
        PLAYLIST,
    }
    assert _sheet_files(root / f"{image}.cue") == [f"{image}.flac"]
    first, second = _reports(root / f"{image}.log")
    assert _filenames(first) == {f"{image}.flac"}
    assert _filenames(second) == {f"{image}.mp3"}


def test_a_range_places_additional_presets_by_their_folder_template(
    tmp_path: Path,
) -> None:
    best = OutputPreset(
        identifier="best",
        name="FLAC best",
        settings=FlacSettings(compression=8),
        folder="Best",
    )
    rip = _rip(
        tmp_path,
        (FLAC, MP3, best),
        keep_wave=True,
        create_cue=False,
        output_mode=OutputMode.RANGE,
    )
    root = rip.plan.destination

    # The first preset lies beside the range's WAV file; the MP3 preset
    # shares the folder and its log; the third preset has its own folder.
    assert _files(rip) == {
        "Range.wav",
        "Range.flac",
        "Range.mp3",
        "Range.log",
        "Range.json",
        "Range.m3u8",
        "Best/Range.flac",
        "Best/Range.log",
        "Best/Range.m3u8",
    }
    first, second = _reports(root / "Range.log")
    assert _filenames(first) == {"Range.flac"}
    assert _filenames(second) == {"Range.mp3"}
    # Private report paths are relative to the album folder, here the
    # chosen output folder itself.
    (third,) = _reports(root / "Best" / "Range.log")
    assert _filenames(third) == {"Best/Range.flac"}
