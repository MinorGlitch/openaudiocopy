"""Recovered append choices keep recorded audio distinct from generated gaps."""

from pathlib import Path

import pytest
from support.writing import wave_file

from openaudiocopy.application.writing.cue import open_cue_text, render_project_cue
from openaudiocopy.application.writing.layout import append_files
from openaudiocopy.application.writing.prepare import prepare_disc
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.model import plan_disc


def test_append_track_modes_distinguish_silent_and_stored_pregaps(
    tmp_path: Path,
) -> None:
    token = CancellationToken()
    paths = (tmp_path / "first.wav", tmp_path / "second.wav")
    audio = tuple(
        wave_file(path, 600 * 588, value=100 + n) for n, path in enumerate(paths)
    )
    tracks = append_files(None, paths, token, add_gap=True)
    stored = append_files(None, paths, token, mode="pregaps")
    assert [t.pregap for t in tracks.project.tracks] == [0, 150]
    assert [t.index_one for t in stored.project.tracks] == [150 * 588, 150 * 588]
    assert [t.pregap for t in stored.project.tracks] == [0, 0]
    for project, expected in (
        (tracks, bytes(150 * 2352) + audio[0] + bytes(150 * 2352) + audio[1]),
        (stored, bytes(150 * 2352) + audio[0] + audio[1]),
    ):
        with prepare_disc(
            project, token, lambda _: None, directory=tmp_path
        ) as prepared:
            assert prepared.pcm.read_bytes() == expected
        cue = render_project_cue(project, tmp_path / "disc.cue", token)
        assert (
            open_cue_text(cue, tmp_path / "disc.cue", token).project == project.project
        )


def test_append_indices_retains_short_clips_and_sector_padding(tmp_path: Path) -> None:
    token = CancellationToken()
    paths = (tmp_path / "first.wav", tmp_path / "second.wav", tmp_path / "third.wav")
    first = wave_file(paths[0], 300 * 588 + 1)
    second = wave_file(paths[1], 20 * 588, value=443)
    third = wave_file(paths[2], 5 * 588, value=600)
    opened = append_files(None, (paths[0],), token)
    original = opened.project
    result = append_files(opened, paths[1:], token, mode="indices")
    assert opened.project == original
    assert len(result.project.tracks) == 1
    assert result.project.tracks[0].indices == (301 * 588, 321 * 588)
    with prepare_disc(result, token, lambda _: None, directory=tmp_path) as prepared:
        assert (
            prepared.pcm.read_bytes()
            == bytes(150 * 2352) + first + bytes(587 * 4) + second + third
        )
    with pytest.raises(ValueError, match="silence inside"):
        render_project_cue(result, tmp_path / "disc.cue", token)


def test_append_indices_to_empty_layout_starts_index_one(tmp_path: Path) -> None:
    token = CancellationToken()
    first, second = tmp_path / "one.wav", tmp_path / "two.wav"
    wave_file(first, 200 * 588)
    wave_file(second, 200 * 588)
    opened = append_files(None, (first, second), token, mode="indices")
    assert len(opened.project.tracks) == 1
    assert opened.project.tracks[0].indices == (200 * 588,)
    assert plan_disc(opened.project).lead_out == 400
    text = render_project_cue(opened, tmp_path / "disc.cue", token)
    assert open_cue_text(text, tmp_path / "disc.cue", token).project == opened.project


def test_changed_existing_source_does_not_rebind_old_slices(tmp_path: Path) -> None:
    token = CancellationToken()
    source = tmp_path / "one.wav"
    wave_file(source, 600 * 588)
    opened = append_files(None, (source,), token)
    wave_file(source, 650 * 588)
    with pytest.raises(ValueError, match="changed"):
        append_files(opened, (source,), token)
    assert opened.project.tracks[0].frames == 600 * 588


def test_a_stored_pregap_that_leaves_a_short_track_is_reported(
    tmp_path: Path,
) -> None:
    token = CancellationToken()
    source = tmp_path / "short.wav"
    wave_file(source, 300 * 588)
    opened = append_files(None, (source,), token, mode="pregaps")
    # As in EAC, the layout keeps it; writing asks before ignoring the limit.
    assert plan_disc(opened.project).short_tracks == (1,)
