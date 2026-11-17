"""Shared audio lifetime, bounded scheduling, failure and retry without rereading."""

import gc
import weakref
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter, encode_flac
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.encoding.queue import EncodingQueue

from .helpers import decode, pcm, pcm_input, request


def test_preflight_with_no_submitted_audio_does_not_retain_batch(
    tmp_path: Path,
) -> None:
    from outputs.helpers import image_drive

    from openaudiocopy.core.jobs.model import JobPhase
    from openaudiocopy.core.jobs.runner import ExtractionJob
    from openaudiocopy.core.planning.plan import make_plan

    drive = image_drive()
    plan = make_plan(
        drive.info, drive.layout, [1], {}, tmp_path, encodings=(OutputPreset(),)
    )
    plan = replace(plan, drive=replace(plan.drive, name="Different drive"))
    queue = EncodingQueue()
    try:
        job = ExtractionJob(plan, drive, CancellationToken(), encoding_queue=queue)
        assert job.run().phase == JobPhase.FAILED
        assert job._encoding_batch is not None
        batch_ref = weakref.ref(job._encoding_batch)
        del job
        gc.collect()
        assert batch_ref() is None
        assert not queue.snapshots()
    finally:
        queue.close()


def test_all_consumers_own_source_until_failed_output_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = pcm_input(tmp_path / ".audio")
    first, second = tmp_path / "one.flac", tmp_path / "two.flac"
    fail = True

    def encode(
        source: Path,
        destination: Path,
        expected: PcmDigest,
        tags: EncoderMetadata,
        preset: OutputPreset,
        identity: EncoderIdentity,
        cancel: CancellationToken,
        progress: Callable[[str, int], None],
    ) -> None:
        if preset.identifier == "second" and fail:
            destination.write_bytes(b"partial")
            raise EncoderError("Synthetic encoder failure")
        encode_flac(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(encode))
    queue = EncodingQueue(2)
    try:
        identifiers = queue.submit(
            (
                request(source, first),
                request(source, second, OutputPreset(identifier="second")),
            ),
            CancellationToken(),
        )
        snapshots = queue.wait(identifiers, CancellationToken())
        assert [s.status for s in snapshots] == [
            EncodingStatus.COMPLETE,
            EncodingStatus.FAILED,
        ]
        assert source.path.is_file() and not second.exists()
        assert not list(tmp_path.glob(".encode-*"))
        original = first.read_bytes()
        fail = False
        queue.retry(identifiers[1])
        snapshots = queue.wait(identifiers, CancellationToken())
        assert all(
            s.status == EncodingStatus.COMPLETE and not s.error for s in snapshots
        )
        assert snapshots[1].attempts == 2
        assert not source.path.exists()
        assert first.read_bytes() == original
        assert decode(first) == decode(second) == pcm()
    finally:
        queue.close()


def test_paused_queue_cancel_and_retry_preserves_source(tmp_path: Path) -> None:
    source = pcm_input(tmp_path / ".audio")
    queue = EncodingQueue()
    try:
        queue.pause(True)
        ids = queue.submit(
            (request(source, tmp_path / "one.flac"),), CancellationToken()
        )
        assert queue.busy and source.path.exists()
        queue.cancel(ids)
        assert (
            queue.wait(ids, CancellationToken())[0].status == EncodingStatus.CANCELLED
        )
        assert source.path.exists() and not (tmp_path / "one.flac").exists()
        queue.pause(False)
        queue.retry(ids[0])
        result = queue.wait(ids, CancellationToken())[0]
        assert result.status == EncodingStatus.COMPLETE and not result.error
        assert not source.path.exists()
    finally:
        queue.close()


@pytest.mark.parametrize("damaged_source", [True, False])
def test_changed_source_or_existing_destination_never_overwrites(
    tmp_path: Path,
    damaged_source: bool,
) -> None:
    source = pcm_input(tmp_path / ".audio")
    output = tmp_path / "one.flac"
    if damaged_source:
        source.path.write_bytes(bytes(len(pcm())))
    else:
        output.write_bytes(b"existing")
    queue = EncodingQueue()
    try:
        ids = queue.submit((request(source, output),), CancellationToken())
        result = queue.wait(ids, CancellationToken())[0]
        assert result.status == EncodingStatus.FAILED
        assert source.path.exists()
        assert (
            not output.exists()
            if damaged_source
            else output.read_bytes() == b"existing"
        )
        queue.discard(ids[0])
        assert not source.path.exists()
    finally:
        queue.close()
