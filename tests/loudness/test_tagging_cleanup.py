"""Interrupted tag copies must not consume more space on each retry."""

import random
from dataclasses import replace
from pathlib import Path

import pytest
from support.grids import all_pairs
from support.loudness import request

from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.tagging.model import FileTags, PreparedTags
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.encoding import Mp3Settings, OutputPreset
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding import loudness
from openaudiocopy.encoding.loudness_model import OutputLoudness
from openaudiocopy.encoding.model import EncodingStatus, PcmInput
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.store import BatchRecord, JobStore
from openaudiocopy.outputs.replacement import file_sha256


@pytest.mark.parametrize(
    ("mp3", "mode", "failure"),
    all_pairs(
        [False, True],
        [GainMode.TRACK, GainMode.ALBUM],
        ["cancel", "write", "hash", "record"],
    ),
)
def test_failed_tag_copy_is_removed_and_scan_survives_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mp3: bool,
    mode: GainMode,
    failure: str,
) -> None:
    preset = OutputPreset(replay_gain=mode)
    if mp3:
        preset = replace(preset, settings=Mp3Settings())
    item = request(tmp_path, "one", preset, batch="album")
    pcm = random.Random(7123).randbytes(44100 * 4 * 8)
    item.source.path.write_bytes(pcm)
    checksums = PcmChecksums()
    checksums.update(pcm)
    item = replace(item, source=PcmInput(item.source.path, checksums.digest()))

    database = tmp_path / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    queue.register_batch(BatchRecord("album", tmp_path, ("one.wav",), ()))
    write = loudness.write_tagged
    digest = loudness.file_sha256
    save = JobStore.save_loudness

    class InterruptedCopy(CancellationToken):
        def __init__(self, token: CancellationToken) -> None:
            super().__init__()
            self.token = token
            self.checks = 0

        def check(self) -> None:
            self.checks += 1
            if self.checks == 2:
                if failure == "write":
                    raise OSError("Synthetic copy failure")
                self.token.cancel()
            self.token.check()

    def interrupted_write(
        source: Path,
        metadata: FileTags,
        sha256: str,
        prepared: PreparedTags,
        target: Path,
        token: CancellationToken,
    ) -> None:
        write(source, metadata, sha256, prepared, target, InterruptedCopy(token))

    def interrupted_hash(path: Path, token: CancellationToken) -> str:
        if path.parent.name == "replaygain":
            token.cancel()
        return digest(path, token)

    def interrupted_record(
        store: JobStore, identifier: str, value: OutputLoudness | None
    ) -> None:
        if value is not None and value.tagged is not None:
            raise OSError("Synthetic record failure")
        save(store, identifier, value)

    try:
        with monkeypatch.context() as patch:
            if failure in ("cancel", "write"):
                patch.setattr(loudness, "write_tagged", interrupted_write)
            elif failure == "hash":
                patch.setattr(loudness, "file_sha256", interrupted_hash)
            else:
                patch.setattr(JobStore, "save_loudness", interrupted_record)

            identifiers = queue.submit((item,), CancellationToken())
            saved = None
            for attempt in range(3):
                if attempt:
                    queue.retry(identifiers[0])
                result = queue.wait(identifiers, CancellationToken())[0]
                assert result.status != EncodingStatus.COMPLETE
                current = queue.store.loudness(identifiers[0])
                assert current is not None and current.tagged is None
                if saved is not None:
                    assert current == saved
                saved = current
                assert file_sha256(saved.staged, CancellationToken()) == saved.sha256
                assert not (saved.staged.parent / "replaygain").exists()
                assert not tuple(saved.staged.parent.glob("gain-*"))
                assert item.source.path.is_file()
                assert not item.destination.exists()

        assert saved is not None
        # A process exit can bypass exception cleanup. The next attempt must
        # reconcile its private unfinished copy before making another one.
        unfinished = saved.staged.parent / "replaygain"
        unfinished.mkdir()
        (unfinished / item.destination.name).write_bytes(b"Interrupted copy")
    finally:
        queue.close()

    def unexpected_scan(*_args: object, **_kwargs: object) -> None:
        pytest.fail("A completed loudness scan must survive retries and restart")

    monkeypatch.setattr(loudness, "scan_file", unexpected_scan)
    queue = EncodingQueue(database=database)
    try:
        queue.retry(identifiers[0])
        result = queue.wait(identifiers, CancellationToken())[0]
        assert result.status == EncodingStatus.COMPLETE, result.error
        assert not result.error
        assert result.validation is not None
        queue.publications.validate_task(result, CancellationToken())
        values = dict(read_file_metadata(item.destination).tags.values)
        assert "REPLAYGAIN_TRACK_GAIN" in values
        assert ("REPLAYGAIN_ALBUM_GAIN" in values) == (mode == GainMode.ALBUM)
        assert not item.source.path.exists()
        assert not tuple(tmp_path.glob(".encode-*"))
    finally:
        queue.close()


@pytest.mark.parametrize("mode", [GainMode.TRACK, GainMode.ALBUM])
def test_recorded_tag_copy_is_reused_after_publication_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: GainMode
) -> None:
    item = request(tmp_path, "one", OutputPreset(replay_gain=mode), batch="album")
    database = tmp_path / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    queue.register_batch(BatchRecord("album", tmp_path, ("one.wav",), ()))

    def fail_publication(*_args: object, **_kwargs: object) -> None:
        raise OSError("Synthetic publication failure")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(queue.publications, "prepare", fail_publication)
            identifiers = queue.submit((item,), CancellationToken())
            result = queue.wait(identifiers, CancellationToken())[0]
            assert result.status != EncodingStatus.COMPLETE
        saved = queue.store.loudness(identifiers[0])
        assert saved is not None and saved.tagged is not None
        assert file_sha256(saved.tagged, CancellationToken()) == saved.tagged_sha256
    finally:
        queue.close()

    def unexpected_write(*_args: object, **_kwargs: object) -> None:
        pytest.fail("A recorded tag copy must not be rewritten")

    monkeypatch.setattr(loudness, "write_tagged", unexpected_write)
    queue = EncodingQueue(database=database)
    try:
        queue.retry(identifiers[0])
        result = queue.wait(identifiers, CancellationToken())[0]
        assert result.status == EncodingStatus.COMPLETE, result.error
        assert not result.error
        assert file_sha256(item.destination, CancellationToken()) == saved.tagged_sha256
        assert not tuple(tmp_path.glob(".encode-*"))
    finally:
        queue.close()
