"""Independent review of album publication and cancellation dependencies."""

from collections.abc import Callable
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.store import BatchRecord

from .test_outputs import request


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
