"""Layout edits, appending with unreadable files, playback and CD-Text size."""

import sys
from dataclasses import replace
from pathlib import Path

import pytest
from support.writing import wave_file

from openaudiocopy.application.writing.layout import append_readable_files
from openaudiocopy.application.writing.playback import LayoutPlayback, disc_frame
from openaudiocopy.application.writing.prepare import prepare_disc
from openaudiocopy.application.writing.project import OpenProject, open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.writing.cd_text import (
    MAX_CD_TEXT_PACKS,
    TOO_MUCH_CD_TEXT,
    cd_text_pack_count,
    check_cd_text_size,
)
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.core.writing.editing import move_tracks, place_tracks, remove_points
from openaudiocopy.core.writing.model import DiscProject, plan_disc


def layout(tmp_path: Path, count: int = 4) -> OpenProject:
    paths = []
    for number in range(count):
        path = tmp_path / f"track{number}.wav"
        wave_file(path, 10 * 44100, value=1000 + number)
        paths.append(path)
    opened = open_files(tuple(paths), CancellationToken())
    tracks = tuple(
        replace(track, title=f"T{number}")
        for number, track in enumerate(opened.project.tracks)
    )
    return replace(opened, project=replace(opened.project, tracks=tracks))


def titles(project: DiscProject) -> list[str]:
    return [track.title for track in project.tracks]


def test_removing_points_deletes_tracks_pregaps_and_indices(tmp_path: Path) -> None:
    project = layout(tmp_path).project
    indexed = replace(
        project.tracks[1],
        index_one=150 * 588,
        indices=(300 * 588, 450 * 588),
    )
    project = replace(project, tracks=(project.tracks[0], indexed, *project.tracks[2:]))

    # INDEX 00 and INDEX 02 of track 2, and the whole of track 4.
    edited = remove_points(project, {(1, 0), (1, 2), (3, 1)})
    assert edited is not None
    assert titles(edited) == ["T0", "T1", "T2"]
    assert edited.tracks[1].index_one == 0
    assert edited.tracks[1].indices == (450 * 588,)
    assert edited.tracks[1].audio == indexed.audio

    everything = {(row, 1) for row in range(len(project.tracks))}
    assert remove_points(project, everything) is None


def test_selected_tracks_move_together_and_stop_at_the_edges(tmp_path: Path) -> None:
    project = layout(tmp_path, 5).project

    moved, rows = move_tracks(project, {1, 3}, -1)
    assert titles(moved) == ["T1", "T0", "T3", "T2", "T4"]
    assert rows == {0, 2}

    moved, rows = move_tracks(project, {3, 4}, 1)
    assert moved is project and rows == {3, 4}

    moved, rows = move_tracks(project, {2, 3}, 1)
    assert titles(moved) == ["T0", "T1", "T4", "T2", "T3"]
    assert rows == {3, 4}


def test_placing_tracks_keeps_their_order(tmp_path: Path) -> None:
    project = layout(tmp_path, 5).project

    placed, rows = place_tracks(project, {0, 2}, 4)
    assert titles(placed) == ["T1", "T3", "T0", "T2", "T4"]
    assert rows == {2, 3}

    placed, rows = place_tracks(project, {4}, 0)
    assert titles(placed) == ["T4", "T0", "T1", "T2", "T3"]
    assert rows == {0}

    placed, rows = place_tracks(project, {1}, 5)
    assert titles(placed) == ["T0", "T2", "T3", "T4", "T1"]
    assert rows == {4}

    with pytest.raises(ValueError):
        place_tracks(project, {7}, 0)


def test_unreadable_files_are_listed_and_the_rest_appended(tmp_path: Path) -> None:
    good = tmp_path / "good.wav"
    wave_file(good, 6 * 44100)
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"not audio")
    missing = tmp_path / "missing.flac"

    result = append_readable_files(None, (broken, good, missing), CancellationToken())
    assert result.opened is not None
    assert len(result.opened.project.tracks) == 1
    assert [file.path for file in result.rejected] == [broken, missing]
    assert all(file.reason for file in result.rejected)

    nothing = append_readable_files(None, (broken,), CancellationToken())
    assert nothing.opened is None and len(nothing.rejected) == 1


def test_layout_playback_matches_the_prepared_disc(tmp_path: Path) -> None:
    opened = layout(tmp_path, 3)
    gap = replace(opened.project.tracks[1], pregap=75, indices=(200 * 588,))
    tracks = (opened.project.tracks[0], gap, opened.project.tracks[2])
    opened = replace(opened, project=replace(opened.project, tracks=tracks))
    playback = LayoutPlayback(opened)
    token = CancellationToken()

    played = bytearray()
    playback.stream(playback.playlist.ranges, token, played.extend)
    with prepare_disc(opened, token, lambda _: None, directory=tmp_path) as disc:
        image = disc.pcm.read_bytes()

    # Playback skips only the two-second prefix before track 1.
    assert bytes(played) == image[disc_frame(0) * 4 :]

    # A position inside track 2's pregap plays from that sector onward.
    plan = plan_disc(opened.project)
    sector = plan.tracks[1].start + 10
    position = playback.position(sector)
    remaining = playback.playlist.remaining(position)
    partial = bytearray()
    playback.stream(remaining, token, partial.extend)
    assert bytes(partial) == image[disc_frame(sector) * 4 :]

    short = SampleRange(
        SampleFramePosition(disc_frame(sector)),
        SampleFramePosition(disc_frame(sector) + 1000),
    )
    piece = bytearray()
    playback.stream((short,), token, piece.extend)
    assert bytes(piece) == image[disc_frame(sector) * 4 : disc_frame(sector) * 4 + 4000]


def test_cd_text_beyond_the_pack_limit_is_refused(tmp_path: Path) -> None:
    opened = layout(tmp_path, 1)
    plan = plan_disc(opened.project)
    assert cd_text_pack_count(plan, WriteOptions()) == 1
    assert cd_text_pack_count(plan, WriteOptions(cd_text=False)) == 0

    # 253 packs of 12 bytes hold 3036 bytes; album and track titles each end
    # in a null byte.
    fits = replace(
        opened.project,
        title="A" * (MAX_CD_TEXT_PACKS * 12 - len("T0") - 2),
    )
    plan = plan_disc(fits)
    assert cd_text_pack_count(plan, WriteOptions()) == MAX_CD_TEXT_PACKS
    check_cd_text_size(plan, WriteOptions())

    too_much = replace(fits, title=fits.title + "A")
    with pytest.raises(ValueError) as refused:
        check_cd_text_size(plan_disc(too_much), WriteOptions())
    assert str(refused.value) == TOO_MUCH_CD_TEXT
    check_cd_text_size(plan_disc(too_much), WriteOptions(cd_text=False))


@pytest.mark.skipif(sys.platform != "linux", reason="libburn renders these packs")
def test_cd_text_pack_count_matches_the_native_writer(tmp_path: Path) -> None:
    from openaudiocopy.devices.writing.native import plan_message
    from openaudiocopy.devices.writing.protocol import run_helper

    opened = layout(tmp_path, 3)
    tracks = tuple(
        replace(
            track,
            title=f"Title {number} " * (number + 3),
            performer="Performer" if number else "",
            isrc="USABC2400123" if number == 1 else "",
        )
        for number, track in enumerate(opened.project.tracks)
    )
    project = replace(opened.project, tracks=tracks, title="Album", composer="Composer")
    opened = replace(opened, project=project)
    token = CancellationToken()
    for options in (
        WriteOptions(),
        WriteOptions(codes=False),
        WriteOptions(include_artist=True, uppercase=True),
    ):
        with prepare_disc(opened, token, lambda _: None, directory=tmp_path) as disc:
            packs = run_helper(
                {"command": "cd-text-packs", "plan": plan_message(disc, options)},
                token,
                lambda _: None,
            )
        assert isinstance(packs, list)
        text_packs = [value for value in packs if not value.startswith("8f")]
        assert len(text_packs) == cd_text_pack_count(disc.plan, options)
