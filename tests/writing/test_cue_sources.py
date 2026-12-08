"""CUE FILE lines that name a file by another extension or letter case."""

import subprocess
import sys
from pathlib import Path

import pytest
from openaudiocopy_flac import executable
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.writing import wave_file, writer

from openaudiocopy.application.cue_sources import find_cue_sources


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


def one(directory: Path, name: str) -> Path:
    found = find_cue_sources(directory, [name], one_per_track=True)
    return found.paths[name]


def test_the_named_file_wins_when_it_exists(tmp_path: Path) -> None:
    wav = touch(tmp_path / "CD 1" / "01 - Song.wav")
    touch(tmp_path / "CD 1" / "01 - Song.flac")

    found = find_cue_sources(tmp_path, ["CD 1\\01 - Song.wav"], one_per_track=True)

    assert found.paths == {"CD 1\\01 - Song.wav": wav.resolve()}
    assert not found.notices


def test_a_compressed_file_of_the_same_name_stands_in(tmp_path: Path) -> None:
    flac = touch(tmp_path / "CD 1" / "01 - Song.flac")
    touch(tmp_path / "CD 1" / "01 - Song.log")

    found = find_cue_sources(tmp_path, ["CD 1/01 - Song.wav"], one_per_track=True)

    assert found.paths["CD 1/01 - Song.wav"] == flac.resolve()
    assert found.notices == ("The CUE names 01 - Song.wav; 01 - Song.flac is used.",)


def test_letter_case_from_windows_is_forgiven(tmp_path: Path) -> None:
    wav = touch(tmp_path / "01 - song.WAV")

    # A case-insensitive file system, as on macOS, may keep the CUE's spelling.
    assert one(tmp_path, "01 - Song.wav").samefile(wav)


def test_renamed_files_of_a_per_track_cue_pair_by_track_number(
    tmp_path: Path,
) -> None:
    # EAC wrote the CUE; the files were then compressed and renamed.
    first = touch(tmp_path / "01 - Starting From Zero (feat. Someone).flac")
    second = touch(tmp_path / "02 - That's It (feat. Others).flac")
    third = touch(tmp_path / "03 - AHH YEA.flac")
    touch(tmp_path / "Album.log")
    names = [
        "01 - Starting From Zero (feat. Someone).wav",
        "02 - Thats It.wav",
        "03 - AHH YEA.wav",
    ]

    found = find_cue_sources(tmp_path, names, one_per_track=True)

    assert list(found.paths.values()) == [
        first.resolve(),
        second.resolve(),
        third.resolve(),
    ]
    assert found.notices == (
        "3 files have other names than the CUE gives; 1 was matched by track "
        "number. Used Files marks them.",
    )
    assert found.cue_names[second.resolve()] == "02 - Thats It.wav"


def test_pairing_by_number_needs_one_file_per_track_and_one_match(
    tmp_path: Path,
) -> None:
    touch(tmp_path / "01 - One.flac")
    touch(tmp_path / "02 - Two.flac")
    touch(tmp_path / "02 - Two (live).flac")

    # An image CUE's single file has no track number to pair by.
    with pytest.raises(ValueError, match="which is not in"):
        find_cue_sources(tmp_path, ["01 - Image.wav"], one_per_track=False)
    with pytest.raises(ValueError, match=r"02 - Two \(live\)\.flac, 02 - Two\.flac"):
        find_cue_sources(tmp_path, ["02 - Other.wav"], one_per_track=True)
    # A file already named by another line cannot serve a second one.
    with pytest.raises(ValueError, match=r"refers to 01 - Renamed\.wav"):
        find_cue_sources(
            tmp_path, ["01 - One.flac", "01 - Renamed.wav"], one_per_track=True
        )


def test_missing_and_ambiguous_files_are_reported(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"refers to Gone\.wav, which is not in"):
        one(tmp_path, "Gone.wav")

    touch(tmp_path / "Two.flac")
    touch(tmp_path / "Two.mp3")
    with pytest.raises(ValueError, match=r"Two\.flac, Two\.mp3 could each be meant"):
        one(tmp_path, "Two.wav")
    # Elsewhere a drive letter names a Windows disc this system cannot reach.
    if sys.platform != "win32":
        with pytest.raises(ValueError, match="unavailable Windows path"):
            one(tmp_path, "D:\\Music\\Two.wav")


def test_the_layout_editor_loads_an_eac_cue_whose_files_were_renamed(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    album = tmp_path / "album"
    (album / "CD 1").mkdir(parents=True)
    source = tmp_path / "source.wav"
    wave_file(source, 300 * 588)
    for name in ("01 - Starting.flac", "02 - That's It (feat. Others).flac"):
        subprocess.run(
            [
                str(executable()),
                "--silent",
                "-o",
                str(album / "CD 1" / name),
                str(source),
            ],
            check=True,
            capture_output=True,
        )
    # EAC's CUE for one file per track, written before the files were compressed
    # and renamed, with Windows separators.
    cue = album / "album.cue"
    cue.write_text(
        'REM COMMENT "ExactAudioCopy v1.6"\n'
        'FILE "CD 1\\01 - Starting.wav" WAVE\n'
        "  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n"
        'FILE "CD 1\\02 - Thats It.wav" WAVE\n'
        "  TRACK 02 AUDIO\n    INDEX 01 00:00:00\n"
    )
    window, _ = writer(qtbot, tmp_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(cue), ""))

    window.open_button.click()
    qtbot.waitUntil(lambda: not window.busy)

    assert window.opened is not None, window.status.text()
    assert window.table.rowCount() == 2
    # One short line; the files themselves are marked in Used Files.
    assert window.status.text() == (
        "2 files have other names than the CUE gives; 1 was matched by track "
        "number. Used Files marks them.\nNot kept in the layout: COMMENT."
    )
    renamed = window.sources.item(1, 1)
    assert renamed is not None and renamed.font().italic()
    assert renamed.toolTip() == "The CUE names this file 02 - Thats It.wav"


def test_a_long_error_wraps_inside_the_layout_editor(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cue = tmp_path / "album.cue"
    long_name = "A very long folder name " * 8 + "/01 - Track.wav"
    cue.write_text(
        f'FILE "{long_name}" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n'
    )
    window, _ = writer(qtbot, tmp_path)
    window.resize(900, 700)
    window.show()
    width = window.width()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(cue), ""))

    window.open_button.click()
    qtbot.waitUntil(lambda: not window.busy)

    assert "which is not in" in window.status.text()
    assert window.status.wordWrap()
    assert window.width() == width
    # The message no longer sets how wide the window must be.
    assert window.minimumSizeHint().width() <= width
