from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from support.loudness import request

from openaudiocopy.audiofiles.loudness import scan_file
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.loudness.tags import gain_edit
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.store import BatchRecord


@pytest.mark.parametrize("mp3", [False, True])
def test_output_scans_the_final_decoded_file(tmp_path: Path, mp3: bool) -> None:
    preset = OutputPreset(replay_gain=GainMode.TRACK)
    if mp3:
        preset = replace(preset, settings=Mp3Settings())
    item = request(tmp_path, "one", preset)
    queue = EncodingQueue()
    try:
        ids = queue.submit((item,), CancellationToken())
        result = queue.wait(ids, CancellationToken())[0]
        assert result.status == EncodingStatus.COMPLETE, result.error
        assert not result.error
        measured = scan_file(item.destination, CancellationToken())
        actual = read_file_metadata(item.destination).tags
        assert actual == gain_edit(measured.measurement).apply(item.tags)
        queue.publications.validate_task(result, CancellationToken())
        assert not item.source.path.exists()
        assert not list(tmp_path.glob(".encode-*"))
    finally:
        queue.close()


@pytest.mark.parametrize("mp3", [False, True])
def test_album_waits_for_members_and_resumes_without_reencoding(
    tmp_path: Path, mp3: bool
) -> None:
    preset = OutputPreset(replay_gain=GainMode.ALBUM)
    if mp3:
        preset = replace(preset, settings=Mp3Settings())
    first = request(tmp_path, "one", preset, batch="album")
    second = request(tmp_path, "two", preset, batch="album")
    database = tmp_path / "private" / "encoding.sqlite3"
    queue = EncodingQueue(database=database)
    queue.register_batch(BatchRecord("album", tmp_path, ("one.wav", "two.wav"), ()))
    ids = queue.submit((first,), CancellationToken())
    waiting = queue.wait(ids, CancellationToken())[0]
    assert waiting.status == EncodingStatus.WAITING_ALBUM, waiting.error
    assert not first.destination.exists()
    assert first.source.path.exists()
    measurement = queue.store.loudness(ids[0])
    queue.close()

    queue = EncodingQueue(database=database)
    try:
        second_ids = queue.submit((second,), CancellationToken())
        results = queue.wait(ids + second_ids, CancellationToken())
        assert all(
            r.status == EncodingStatus.COMPLETE and not r.error for r in results
        ), results
        first_tags = dict(read_file_metadata(first.destination).tags.values)
        second_tags = dict(read_file_metadata(second.destination).tags.values)
        assert (
            first_tags["REPLAYGAIN_ALBUM_GAIN"] == second_tags["REPLAYGAIN_ALBUM_GAIN"]
        )
        assert (
            first_tags["REPLAYGAIN_TRACK_GAIN"] != second_tags["REPLAYGAIN_TRACK_GAIN"]
        )
        assert measurement is not None
        saved = queue.store.loudness(ids[0])
        assert saved is not None and saved.track == measurement.track
        for result in results:
            queue.publications.validate_task(result, CancellationToken())
        assert not first.source.path.exists() and not second.source.path.exists()
        assert not list(tmp_path.glob(".encode-*"))
    finally:
        queue.close()


def test_cancelled_waiting_album_is_not_published_by_another_worker(
    tmp_path: Path,
) -> None:
    preset = OutputPreset(replay_gain=GainMode.ALBUM)
    first = request(tmp_path, "one", preset, batch="album")
    second = request(tmp_path, "two", preset, batch="album")
    queue = EncodingQueue()
    queue.register_batch(BatchRecord("album", tmp_path, ("one.wav", "two.wav"), ()))
    try:
        first_ids = queue.submit((first,), CancellationToken())
        assert queue.wait(first_ids, CancellationToken())[0].status == (
            EncodingStatus.WAITING_ALBUM
        )
        queue.cancel(first_ids)
        second_ids = queue.submit((second,), CancellationToken())
        results = queue.wait(first_ids + second_ids, CancellationToken())
        assert results[0].status == EncodingStatus.CANCELLED
        assert not first.destination.exists()
        assert not second.destination.exists()

        queue.retry(first_ids[0])
        results = queue.wait(first_ids + second_ids, CancellationToken())
        assert all(
            item.status == EncodingStatus.COMPLETE and not item.error
            for item in results
        )
    finally:
        queue.close()


def test_discard_cannot_delete_a_hidden_album_dependency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    preset = OutputPreset(replay_gain=GainMode.ALBUM)
    first = request(tmp_path, "one", preset, batch="album")
    second = request(tmp_path, "two", preset, batch="album")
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
    ) -> CodecValidation:
        if source.name == "two.pcm":
            raise OSError("Synthetic encoder failure")
        return original(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(fail_second))
    queue = EncodingQueue()
    queue.register_batch(BatchRecord("album", tmp_path, ("one.wav", "two.wav"), ()))
    try:
        identifiers = queue.submit((first, second), CancellationToken())
        results = queue.wait(identifiers, CancellationToken())
        assert [item.status for item in results] == [
            EncodingStatus.WAITING_ALBUM,
            EncodingStatus.FAILED,
        ]
        queue.discard(identifiers[0])
        # Discarding an unfinished album must discard the whole dependency group.
        assert not queue.snapshots()
        assert not first.source.path.exists()
        assert not second.source.path.exists()
        assert not tuple(tmp_path.glob(".encode-*"))
    finally:
        queue.close()
