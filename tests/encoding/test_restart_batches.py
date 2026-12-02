"""Durable dependencies and ownership beyond an individual codec invocation."""

from collections.abc import Callable
from pathlib import Path

import pytest
from pytest import MonkeyPatch
from support.encoding import decode, pcm, pcm_input, request
from support.extraction_jobs import saved_manifest
from support.outputs import image_drive

from openaudiocopy.application.extraction_tasks.service import ExtractionTasks
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter, encode_flac
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.store import BatchRecord


def test_virtual_extraction_resumes_presets_and_late_cue(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    drive = image_drive()
    catalog = tmp_path / "private"
    tasks = ExtractionTasks(catalog)
    failed = True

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
        if failed:
            raise OSError("Unavailable encoder")
        encode_flac(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(encode))
    (tmp_path / "output").mkdir()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path / "output",
        encodings=(
            OutputPreset(identifier="one"),
            OutputPreset(identifier="two", folder="Two"),
        ),
        create_cue=True,
    )
    try:
        result = tasks.start(plan, drive, CancellationToken(), lambda _: None)
        assert result.phase == JobPhase.FAILED
        # Nothing is published while encoding is unfinished.
        assert not [p for p in plan.output_directory.iterdir() if p.is_file()]
        original_passes = tuple(track.passes for track in result.tracks)
        assert result.encoding_tasks and result.retained_audio
    finally:
        tasks.close()
    failed = False
    tasks = ExtractionTasks(catalog)
    try:
        completed = tasks.resume(plan.job_id, CancellationToken(), lambda _: None)
        assert completed.phase == JobPhase.COMPLETED, completed.failure
        assert tuple(track.passes for track in completed.tracks) == original_passes
        assert len(completed.encodings) == 4
        assert all(
            item.status == EncodingStatus.COMPLETE for item in completed.encodings
        )
        assert len(tuple(plan.output_directory.rglob("*.flac"))) == 4
        assert len(tuple(plan.output_directory.rglob("*.cue"))) == 2
        assert not tuple(plan.output_directory.rglob("*.pcm"))
        assert saved_manifest(plan)["result"]["phase"] == JobPhase.COMPLETED
        assert not completed.encoding_tasks and not completed.retained_audio
        assert not tasks.store.pending()
    finally:
        tasks.close()


def test_partial_optical_source_is_visible_but_cannot_resume(tmp_path: Path) -> None:
    path = tmp_path / "private" / "queue.sqlite3"
    queue = EncodingQueue(database=path)
    queue.store.add_batch(BatchRecord("batch", tmp_path / "output", ("Track.wav",), ()))
    source = tmp_path / "output" / ".audio" / "partial.pcm"
    queue.pcm_files.reserve(source, "batch")
    source.write_bytes(b"partial")
    queue.close()
    queue = EncodingQueue(database=path)
    try:
        assert queue.snapshots() == ()
        assert queue.interrupted_batches() == (("batch", tmp_path / "output", 1),)
        queue.discard_batch("batch")
        assert not source.exists()
        assert queue.interrupted_batches() == ()
    finally:
        queue.close()


def test_missing_working_volume_and_changed_destination_are_retryable(
    tmp_path: Path,
) -> None:
    source = pcm_input(tmp_path / "volume" / ".audio")
    path = tmp_path / "private" / "jobs.sqlite3"
    queue = EncodingQueue(database=path)
    ids = queue.submit(
        (request(source, tmp_path / "volume" / "out.flac"),),
        CancellationToken(),
        deferred=True,
    )
    queue.close()
    (tmp_path / "volume").rename(tmp_path / "unmounted")
    queue = EncodingQueue(database=path)
    try:
        queue.retry(ids[0])
        result = queue.wait(ids, CancellationToken())[0]
        assert result.status == EncodingStatus.UNAVAILABLE
        assert not (tmp_path / "volume").exists()
        (tmp_path / "unmounted").rename(tmp_path / "volume")
        queue.retry(ids[0])
        result = queue.wait(ids, CancellationToken())[0]
        assert result.status == EncodingStatus.COMPLETE, result.error
        assert decode(result.request.destination) == pcm()
    finally:
        queue.close()


@pytest.mark.parametrize("damage", ["delete", "corrupt"])
def test_completed_dependencies_are_revalidated_before_cue_and_cleanup(
    tmp_path: Path, monkeypatch: MonkeyPatch, damage: str
) -> None:
    drive = image_drive()
    database = tmp_path / "private" / "encoding.sqlite3"
    queue = EncodingQueue(database=database)
    original_encode = FlacAdapter.encode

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
            raise OSError("Second output failed")
        original_encode(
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
        create_cue=True,
    )
    result = ExtractionJob(plan, drive, CancellationToken(), encoding_queue=queue).run()
    assert result.phase == JobPhase.FAILED
    first, second = queue.snapshots()
    assert first.status == EncodingStatus.COMPLETE
    queue.close()
    if damage == "delete":
        first.request.destination.unlink()
    else:
        first.request.destination.write_bytes(b"Damaged output")
    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(original_encode))
    queue = EncodingQueue(database=database)
    try:
        queue.retry(second.identifier)
        queue.wait((second.identifier,), CancellationToken())
        assert queue.snapshots((first.identifier,))[0].status == EncodingStatus.FAILED
        assert queue.snapshots((second.identifier,))[0].error
        assert second.request.source.path.exists()
        assert not tuple(plan.output_directory.rglob("*.cue"))
    finally:
        queue.close()


def test_refused_discard_keeps_visible_and_persisted_task(tmp_path: Path) -> None:
    database = tmp_path / "jobs.sqlite3"
    queue = EncodingQueue(database=database)
    planned = request(pcm_input(tmp_path / ".audio"), tmp_path / "out.flac")
    identifiers = queue.submit((planned,), CancellationToken(), deferred=True)
    queue.close()
    replacement = tmp_path / "replacement.pcm"
    replacement.write_bytes(pcm())
    replacement.replace(planned.source.path)
    queue = EncodingQueue(database=database)
    try:
        with pytest.raises(ValueError, match="replaced"):
            queue.discard(identifiers[0])
        assert len(queue.snapshots()) == len(queue.store.tasks()) == 1
        assert queue.snapshots()[0].identifier == identifiers[0]
        assert planned.source.path.exists()
    finally:
        queue.close()


def test_parallel_outputs_share_one_serialized_source_cleanup(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from threading import Barrier
    from time import sleep

    source = pcm_input(tmp_path / ".audio")
    queue = EncodingQueue(workers=2)
    rendezvous = Barrier(2)
    original_release = queue._release
    original_unlink = Path.unlink
    deletions = 0

    def release(
        path: Path, *, deliberate: bool = False, excluding: str | None = None
    ) -> None:
        rendezvous.wait(timeout=10)
        original_release(path, deliberate=deliberate, excluding=excluding)

    def unlink(path: Path, missing_ok: bool = False) -> None:
        nonlocal deletions
        if path == source.path:
            deletions += 1
            sleep(0.05)
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(queue, "_release", release)
    monkeypatch.setattr(Path, "unlink", unlink)
    try:
        identifiers = queue.submit(
            (
                request(source, tmp_path / "one.flac"),
                request(source, tmp_path / "two.flac", OutputPreset(identifier="two")),
            ),
            CancellationToken(),
        )
        finished = queue.wait(identifiers, CancellationToken())
        assert all(
            item.status == EncodingStatus.COMPLETE and not item.error
            for item in finished
        ), finished
        assert deletions == 1
        assert not source.path.exists()
        assert all(decode(item.request.destination) == pcm() for item in finished)
    finally:
        queue.close()
