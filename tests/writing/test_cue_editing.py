"""CUE edits and saves preserve the authored layout without touching its sources."""

import os
from dataclasses import replace
from pathlib import Path

import pytest
from support.writing import wave_file

from openaudiocopy.application.writing.cue import (
    open_cue_text,
    render_project_cue,
    save_project_cue,
)
from openaudiocopy.application.writing.prepare import prepare_disc
from openaudiocopy.application.writing.project import open_cue, open_files
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.writing.model import AudioSlice, plan_disc


def test_file_tracks_roundtrip_metadata_flags_and_generated_gaps(
    tmp_path: Path,
) -> None:
    token = CancellationToken()
    first, second = tmp_path / "one.wav", tmp_path / "two.wav"
    wave_file(first, 450 * 588 + 17)
    wave_file(second, 500 * 588)
    opened = open_files((first, second), token)
    a, b = opened.project.tracks
    project = replace(
        opened.project,
        title="Album",
        performer="Album artist",
        composer="Album composer",
        catalog="0123456789012",
        tracks=(
            replace(a, pregap=75, postgap=20, title="One", performer=""),
            replace(
                b,
                pregap=75,
                title="Two",
                performer="Singer",
                composer="Composer",
                isrc="USABC2300001",
                indices=(150 * 588,),
                pre_emphasis=True,
                copy_permitted=True,
            ),
        ),
    )
    opened = replace(opened, project=project)
    folder = tmp_path / "sheets"
    folder.mkdir()
    path = folder / "disc.cue"
    text = render_project_cue(opened, path, token)
    assert 'FILE "../one.wav" WAVE' in text
    # Both tracks declare one second: the first track's PREGAP does not count
    # the mandatory two-second prefix.
    assert text.count("PREGAP 00:01:00") == 2
    assert "PREGAP 00:03:00" not in text
    assert 'PERFORMER ""' in text
    assert save_project_cue(opened, path, token) == path
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    actual = open_cue(path, token)
    assert actual.project == project
    assert plan_disc(actual.project) == plan_disc(project)


def test_image_roundtrip_preserves_recorded_pregap_indices_and_pcm(
    tmp_path: Path,
) -> None:
    token = CancellationToken()
    pcm = wave_file(tmp_path / "image.wav", 900 * 588)
    path = tmp_path / "image.cue"
    text = (
        'FILE "image.wav" WAVE\nTRACK 01 AUDIO\n'
        'TITLE "One"\nINDEX 00 00:00:00\nINDEX 01 00:01:00\n'
        'INDEX 02 00:02:00\nTRACK 02 AUDIO\nTITLE "Two"\n'
        "INDEX 00 00:06:00\nINDEX 01 00:07:00\nINDEX 02 00:08:00\n"
    )
    opened = open_cue_text(text, path, token)
    rendered = render_project_cue(opened, path, token)
    actual = open_cue_text(rendered, path, token)
    assert actual.project == opened.project
    with prepare_disc(actual, token, lambda _: None, directory=tmp_path) as prepared:
        assert prepared.pcm.read_bytes() == bytes(150 * 2352) + pcm
    assert not path.exists()


@pytest.mark.parametrize("change", ["trim", "repeat", "silence", "prefix", "quotes"])
def test_unrepresentable_projects_never_publish_misleading_cue(
    tmp_path: Path, change: str
) -> None:
    token = CancellationToken()
    wave_file(tmp_path / "audio.wav", 800 * 588)
    opened = open_files((tmp_path / "audio.wav",), token)
    track = opened.project.tracks[0]
    piece = track.audio[0]
    if change == "trim":
        project = replace(
            opened.project,
            tracks=(replace(track, audio=(replace(piece, frames=700 * 588),)),),
        )
    elif change == "repeat":
        project = replace(opened.project, tracks=(track, track))
    elif change == "silence":
        project = replace(
            opened.project,
            tracks=(replace(track, audio=(*track.audio, AudioSlice(None, 0, 588))),),
        )
    elif change == "prefix":
        project = replace(opened.project, prefix=(replace(piece, frames=150 * 588),))
    else:
        project = replace(opened.project, title='The "album"')
    path = tmp_path / "disc.cue"
    with pytest.raises(ValueError, match="CUE"):
        save_project_cue(replace(opened, project=project), path, token)
    assert not path.exists()
    assert not tuple(tmp_path.glob(".oac-cue-*"))


def test_invalid_or_cancelled_edit_does_not_mutate_existing_project(
    tmp_path: Path,
) -> None:
    token = CancellationToken()
    wave_file(tmp_path / "audio.wav", 800 * 588)
    opened = open_files((tmp_path / "audio.wav",), token)
    original = opened.project
    with pytest.raises(ValueError):
        open_cue_text("INVALID", tmp_path / "disc.cue", token)
    assert opened.project == original
    token.cancel()
    with pytest.raises(JobCancelled):
        save_project_cue(opened, tmp_path / "disc.cue", token)
    assert not (tmp_path / "disc.cue").exists()


def test_existing_cue_is_replaced_only_after_validation(tmp_path: Path) -> None:
    token = CancellationToken()
    wave_file(tmp_path / "audio.wav", 300 * 588)
    opened = open_files((tmp_path / "audio.wav",), token)
    path = tmp_path / "disc.cue"
    path.write_bytes(b"original")
    invalid = replace(opened, project=replace(opened.project, title='Quote "'))
    with pytest.raises(ValueError):
        save_project_cue(invalid, path, token)
    assert path.read_bytes() == b"original"
    save_project_cue(opened, path, token)
    assert open_cue(path, token).project == opened.project


def test_source_changes_and_hardlink_destination_are_rejected(tmp_path: Path) -> None:
    token = CancellationToken()
    source = tmp_path / "audio.wav"
    original = wave_file(source, 300 * 588)
    opened = open_files((source,), token)
    alias = tmp_path / "audio.cue"
    alias.hardlink_to(source)
    with pytest.raises(ValueError, match="audio source"):
        save_project_cue(opened, alias, token)
    assert source.read_bytes().endswith(original)
    # Move the time on explicitly: Windows' clock can return the same time
    # for a touch this soon after the file was written.
    status = source.stat()
    os.utime(source, ns=(status.st_atime_ns, status.st_mtime_ns + 1_000_000_000))
    with pytest.raises(ValueError, match="changed"):
        render_project_cue(opened, tmp_path / "disc.cue", token)


def test_import_reports_metadata_the_disc_layout_cannot_retain(tmp_path: Path) -> None:
    wave_file(tmp_path / "audio.wav", 300 * 588)
    text = (
        'REM GENRE "Jazz"\nFILE "audio.wav" WAVE\nTRACK 01 AUDIO\n'
        'REM COMPOSER "First"\nREM COMPOSER "Second"\nINDEX 01 00:00:00\n'
    )
    opened = open_cue_text(text, tmp_path / "disc.cue", CancellationToken())
    assert any("GENRE" in notice for notice in opened.notices)
    assert "Only one value kept for repeated COMPOSER." in opened.notices
