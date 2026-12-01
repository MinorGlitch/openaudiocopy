"""Playlist files describe the actual checked outputs in their published order."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.models.playlist import PlaylistEntry, PlaylistSettings
from openaudiocopy.core.models.units import (
    SAMPLE_RATE,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive
from openaudiocopy.encoding.planning import extraction_encoding
from openaudiocopy.outputs.extraction_playlists import publish_wave_playlist
from openaudiocopy.outputs.playlist import render_playlist
from openaudiocopy.outputs.wave import OutputIntegrityError


def test_extended_playlist_uses_relative_paths_and_safe_metadata(
    tmp_path: Path,
) -> None:
    content = render_playlist(
        (
            PlaylistEntry(tmp_path / "#é.flac", SAMPLE_RATE * 182 + 42, "A\nB\rC"),
            PlaylistEntry(tmp_path / "folder" / "second.flac", SAMPLE_RATE, "D"),
        ),
        tmp_path / "album.m3u8",
        extended=True,
        encoding="utf-8",
    )
    assert (
        content
        == (
            "#EXTM3U\n#EXTINF:182,A B C\n./#é.flac\n#EXTINF:1,D\n./folder/second.flac\n"
        ).encode()
    )


def test_plain_legacy_playlist_preserves_selected_encoding(tmp_path: Path) -> None:
    assert (
        render_playlist(
            (PlaylistEntry(tmp_path / "café.wav", 10, "unused"),),
            tmp_path / "album.m3u",
            extended=False,
            encoding="cp1252",
        )
        == b"./caf\xe9.wav\n"
    )
    with pytest.raises(ValueError, match="enable UTF-8"):
        render_playlist(
            (PlaylistEntry(tmp_path / "море.wav", 10, "Title"),),
            tmp_path / "album.m3u",
            extended=True,
            encoding="cp1252",
        )


@pytest.mark.parametrize("name", ["one\ntwo.wav", "one\rtwo.wav", "one\x00two.wav"])
def test_playlist_rejects_filename_directives(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="line breaks or NUL"):
        render_playlist(
            (PlaylistEntry(tmp_path / name, 10, "Title"),),
            tmp_path / "album.m3u8",
            extended=True,
            encoding="utf-8",
        )


@pytest.mark.parametrize("mode", tuple(OutputMode))
def test_every_extraction_arrangement_lists_each_actual_file_once(
    tmp_path: Path, mode: OutputMode
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "First", 2: "Second"},
        tmp_path,
        album=AlbumMetadata("Album", "Artist"),
        output_mode=mode,
        playlist=PlaylistSettings(enabled=True),
        range_name="Selection",
        selection=SampleRange(
            SampleFramePosition(3 * 588), SampleFramePosition(20 * 588)
        )
        if mode == OutputMode.RANGE
        else None,
        catalog=CatalogSettings(0, 1, 0, 0) if mode == OutputMode.CATALOG else None,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.playlists) == 1
    playlist = result.playlists[0]
    lines = playlist.read_text().splitlines()
    assert lines[0] == "#EXTM3U"
    files = [line for line in lines if not line.startswith("#")]
    assert [playlist.parent / path for path in files] == [
        output.path for output in result.outputs
    ]
    assert len(files) == len(set(files)) == len(plan.output.files)
    if mode == OutputMode.RANGE:
        assert "#EXTINF:0,Artist - Selection" in lines
    elif mode == OutputMode.INDICES:
        assert any("Index 02" in line for line in lines)


def test_trimmed_duration_comes_from_rendered_audio(tmp_path: Path) -> None:
    layout = DiscLayout(
        "playlist-trim",
        (DiscTrack(1, SectorAddress(0), SectorAddress(225)),),
        SectorAddress(225),
    )
    audio = bytes(SAMPLE_RATE * 4) + b"\x01\x00\x02\x00" * SAMPLE_RATE
    audio += bytes(SAMPLE_RATE * 4)
    drive = VirtualDrive(layout, MemoryPcm(audio))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {1: "Trimmed"},
        tmp_path,
        playlist=PlaylistSettings(enabled=True),
        trim_silence=True,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert result.outputs[0].digest.frames == SAMPLE_RATE
    assert "#EXTINF:1,Trimmed" in result.playlists[0].read_text()


def test_test_only_does_not_publish_playlist(tmp_path: Path) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        playlist=PlaylistSettings(enabled=True),
        operation=ExtractionOperation.TEST,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED
    assert not result.outputs and not result.playlists
    assert not tuple(plan.output_directory.rglob("*.m3u*"))


def test_cancellation_does_not_publish_a_partial_wave_playlist(tmp_path: Path) -> None:
    drive = image_drive()
    cancel = CancellationToken()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        playlist=PlaylistSettings(enabled=True),
    )

    def progress(event: JobProgress) -> None:
        if event.track_number == 2:
            cancel.cancel()

    result = ExtractionJob(
        plan, drive, cancel, ExtractionProgress(plan, progress)
    ).run()
    assert result.phase == JobPhase.CANCELLED
    assert len(result.outputs) == 1
    assert not result.playlists
    assert not tuple(plan.output_directory.rglob("*.m3u*"))


@pytest.mark.parametrize("damage", ["missing", "changed", "unchecked"])
def test_wave_playlist_requires_present_unchanged_checked_outputs(
    tmp_path: Path, damage: str
) -> None:
    drive = image_drive()
    plan = make_plan(drive.info, drive.layout, [1, 2], {}, tmp_path)
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED
    configured = replace(plan, playlist=PlaylistSettings(enabled=True))
    outputs = result.outputs
    staging = plan.output_directory / ".playlist-test"
    staging.mkdir()
    if damage == "missing":
        outputs[0].path.unlink()
    elif damage == "changed":
        with outputs[0].path.open("r+b") as stream:
            stream.seek(-4, 2)
            stream.write(bytes(4))
    else:
        outputs = (replace(outputs[0], checked=False), *outputs[1:])

    if damage == "unchecked":
        assert (
            publish_wave_playlist(
                extraction_encoding(configured),
                outputs,
                plan.output_directory,
                staging,
                CancellationToken(),
            )
            == ()
        )
    else:
        with pytest.raises((OSError, OutputIntegrityError)):
            publish_wave_playlist(
                extraction_encoding(configured),
                outputs,
                plan.output_directory,
                staging,
                CancellationToken(),
            )
    assert not tuple(plan.output_directory.rglob("*.m3u*"))


def test_range_playlist_collision_preserves_existing_file_before_reading(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    existing = tmp_path / "Selection.m3u8"
    existing.write_text("Existing user playlist")
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=OutputMode.RANGE,
        range_name="Selection",
        selection=SampleRange(
            SampleFramePosition(3 * 588), SampleFramePosition(20 * 588)
        ),
        playlist=PlaylistSettings(enabled=True),
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.FAILED
    assert not result.outputs
    assert existing.read_text() == "Existing user playlist"
