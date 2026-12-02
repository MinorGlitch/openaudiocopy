"""Durable playlist dependencies use final encoder outputs, including after retry."""

from collections.abc import Callable
from pathlib import Path

import pytest
from pytest import MonkeyPatch
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.publication import Publications
from openaudiocopy.encoding.queue import EncodingQueue


@pytest.mark.parametrize("keep_wave", [False, True])
@pytest.mark.parametrize(
    "mode", [OutputMode.TRACKS, OutputMode.IMAGE, OutputMode.RANGE]
)
def test_each_output_folder_has_one_playlist_of_its_first_preset(
    tmp_path: Path, keep_wave: bool, mode: OutputMode
) -> None:
    drive = image_drive()
    presets = (
        OutputPreset(identifier="one"),
        OutputPreset(identifier="two", folder="Second"),
        OutputPreset(identifier="three", settings=Mp3Settings()),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=presets,
        keep_wave=keep_wave,
        album=AlbumMetadata("Album", "Artist"),
        output_mode=mode,
        playlist=PlaylistSettings(enabled=True),
        selection=SampleRange(
            SampleFramePosition(3 * 588), SampleFramePosition(20 * 588)
        )
        if mode == OutputMode.RANGE
        else None,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == JobPhase.COMPLETED, result.failure

    # Kept WAV files and the MP3 files beside the first preset's have no
    # playlist of their own; the second folder has its preset's.
    assert {playlist.parent for playlist in result.playlists} == {
        tmp_path.joinpath(*plan.album_folder),
        tmp_path / "Second",
    }
    listed = []
    for playlist in result.playlists:
        files = [
            playlist.parent / line
            for line in playlist.read_text().splitlines()
            if line and not line.startswith("#")
        ]
        assert all(file.is_file() for file in files)
        assert {file.suffix for file in files} == {".flac"}
        listed.extend(files)
    assert set(listed) == {
        output.path for output in result.outputs if output.preset in ("one", "two")
    }
    assert len(listed) == len(set(listed))


@pytest.mark.parametrize("cancel_encoder", [False, True])
def test_playlist_request_survives_failed_encoding_and_process_restart(
    tmp_path: Path, monkeypatch: MonkeyPatch, cancel_encoder: bool
) -> None:
    drive = image_drive()
    database = tmp_path / "private" / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    original = FlacAdapter.encode

    def fail_second(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> None:
        if destination.stem.startswith("02"):
            if cancel_encoder:
                raise JobCancelled()
            raise OSError("Second encoder failed")
        original(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(fail_second))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "First", 2: "Second"},
        tmp_path,
        encodings=(OutputPreset(),),
        playlist=PlaylistSettings(enabled=True, extended=False, utf8=False),
        create_cue=True,
    )
    result = ExtractionJob(plan, drive, CancellationToken(), encoding_queue=queue).run()
    assert result.phase == JobPhase.FAILED
    assert not result.playlists
    assert not tuple(plan.output_directory.rglob("*.m3u*"))
    first, second = queue.snapshots()
    assert first.status == EncodingStatus.COMPLETE
    assert second.status == (
        EncodingStatus.CANCELLED if cancel_encoder else EncodingStatus.FAILED
    )
    saved = queue.store.batches()[0].playlists
    queue.close()

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(original))
    queue = EncodingQueue(database=database)
    try:
        assert queue.store.batches()[0].playlists == saved
        queue.retry(second.identifier)
        snapshot = queue.wait((second.identifier,), CancellationToken())[0]
        assert snapshot.status == EncodingStatus.COMPLETE, snapshot.error
        paths = queue.completion.playlist_paths(snapshot.request.batch_id or "")
        assert len(paths) == 1 and paths[0].suffix == ".m3u"
        assert paths[0].read_text().splitlines() == [
            "./01 - First.flac",
            "./02 - Second.flac",
        ]
        assert len(tuple(plan.output_directory.rglob("*.cue"))) == 1
    finally:
        queue.close()


def test_interrupted_playlist_publication_resumes_without_reencoding(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    drive = image_drive()
    database = tmp_path / "private" / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    original = Publications.finish

    def interrupted(
        self: Publications, identifier: str, cancel: CancellationToken
    ) -> tuple[Path, ...]:
        if identifier.startswith("playlist:"):
            raise OSError("Interrupted after journal preparation")
        return original(self, identifier, cancel)

    monkeypatch.setattr(Publications, "finish", interrupted)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        playlist=PlaylistSettings(enabled=True),
    )
    result = ExtractionJob(plan, drive, CancellationToken(), encoding_queue=queue).run()
    assert result.phase == JobPhase.FAILED
    assert not result.playlists
    completed_audio = tuple(plan.output_directory.rglob("*.flac"))
    assert len(completed_audio) == 2
    hashes = {path: path.read_bytes() for path in completed_audio}
    batch_id = queue.store.batches()[0].identifier
    assert queue.store.publication(f"playlist:{batch_id}:0") is not None
    queue.close()

    monkeypatch.setattr(Publications, "finish", original)

    def unexpected_encoding(*_args: object) -> None:
        raise AssertionError("Completed audio must not be encoded again")

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(unexpected_encoding))
    queue = EncodingQueue(database=database)
    try:
        for snapshot in queue.snapshots():
            if snapshot.status != EncodingStatus.COMPLETE or snapshot.error:
                queue.retry(snapshot.identifier)
        snapshots = queue.wait(result.encoding_tasks, CancellationToken())
        assert all(
            item.status == EncodingStatus.COMPLETE and not item.error
            for item in snapshots
        )
        assert len(queue.completion.playlist_paths(batch_id)) == 1
        assert hashes == {path: path.read_bytes() for path in completed_audio}
        assert not tuple(plan.output_directory.rglob(".companion-*"))
    finally:
        queue.close()


@pytest.mark.parametrize("damage", ["delete", "replace"])
def test_changed_completed_output_blocks_playlist_after_retry(
    tmp_path: Path, monkeypatch: MonkeyPatch, damage: str
) -> None:
    drive = image_drive()
    database = tmp_path / "private" / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    original = FlacAdapter.encode

    def fail_second(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> None:
        if destination.stem.startswith("02"):
            raise OSError("Second encoder failed")
        original(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(fail_second))
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        playlist=PlaylistSettings(enabled=True),
    )
    result = ExtractionJob(plan, drive, CancellationToken(), encoding_queue=queue).run()
    assert result.phase == JobPhase.FAILED
    first, second = queue.snapshots()
    queue.close()
    if damage == "delete":
        first.request.destination.unlink()
    else:
        first.request.destination.write_bytes(b"Different file")
    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(original))
    queue = EncodingQueue(database=database)
    try:
        queue.retry(second.identifier)
        outcome = queue.wait((second.identifier,), CancellationToken())[0]
        assert outcome.error
        assert not tuple(plan.output_directory.rglob("*.m3u*"))
        assert queue.snapshots((first.identifier,))[0].status == EncodingStatus.FAILED
    finally:
        queue.close()
