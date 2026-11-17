"""Independent end-to-end probes of queue ownership and process failure edges."""

import gc
import weakref
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest
from outputs.helpers import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset, front_cover
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter, encode_flac
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.encoding.queue import EncodingQueue

from .helpers import decode


def test_removing_finished_task_during_extraction_cannot_break_batch_result(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        create_cue=True,
    )
    queue = EncodingQueue()
    removal_attempted = False

    def remove_completed_first_task(event: JobProgress) -> None:
        nonlocal removal_attempted
        if (
            removal_attempted
            or event.phase != JobPhase.READING
            or event.track_number != 2
        ):
            return
        removal_attempted = True
        identifiers = tuple(item.identifier for item in queue.snapshots())
        assert len(identifiers) == 1
        queue.wait(identifiers, CancellationToken())
        # Refusing removal while a batch owns the result is also valid.
        with suppress(ValueError):
            queue.discard(identifiers[0])

    try:
        result = ExtractionJob(
            plan,
            drive,
            CancellationToken(),
            ExtractionProgress(plan, remove_completed_first_task),
            encoding_queue=queue,
        ).run()
        assert removal_attempted
        assert result.phase == JobPhase.COMPLETED, result.failure
        assert len(result.outputs) == 2
        assert len(result.cue_sheets) == 1
        assert not result.retained_audio
    finally:
        queue.close()


def test_removing_last_queue_consumer_releases_batch_and_artwork(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        encodings=(OutputPreset(embed_cover=False),),
        tags=AudioTags(pictures=front_cover(bytes(1024 * 1024))),
    )
    queue = EncodingQueue()
    try:
        job = ExtractionJob(plan, drive, CancellationToken(), encoding_queue=queue)
        result = job.run()
        assert result.phase == JobPhase.COMPLETED
        reference = weakref.ref(job._encoding_batch)
        queue.discard(result.encoding_tasks[0])
        del job, plan, result
        gc.collect()
        assert not queue.snapshots()
        assert reference() is None
    finally:
        queue.close()


def test_removed_successful_row_remains_available_for_retry_cue_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        create_cue=True,
    )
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
        if fail and destination.stem.startswith("02"):
            raise EncoderError("Second output failed")
        encode_flac(
            source,
            destination,
            expected,
            tags,
            preset,
            identity,
            cancel,
            progress,
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(encode))
    queue = EncodingQueue()
    try:
        result = ExtractionJob(
            plan,
            drive,
            CancellationToken(),
            encoding_queue=queue,
        ).run()
        assert result.phase == JobPhase.FAILED
        first, second = queue.snapshots()
        assert first.status == EncodingStatus.COMPLETE
        assert second.status == EncodingStatus.FAILED
        queue.discard(first.identifier)
        fail = False
        queue.retry(second.identifier)
        retried = queue.wait((second.identifier,), CancellationToken())[0]
        assert retried.status == EncodingStatus.COMPLETE and not retried.error
        assert len(list(tmp_path.rglob("*.cue"))) == 1
        assert first.request.destination.is_file()
        assert not list(tmp_path.rglob("*.pcm"))
    finally:
        queue.close()


def test_image_cue_collision_rolls_back_only_new_audio_then_retry_succeeds(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        output_mode=OutputMode.IMAGE,
    )
    cue = (
        plan.destination
        / f"OpenAudioCopy-{plan.job_id}"
        / "flac"
        / plan.output.cue_sheets[0].filename
    )
    planted = False

    def create_existing_cue(event: JobProgress) -> None:
        nonlocal planted
        if event.phase == JobPhase.READING and not planted:
            planted = True
            cue.parent.mkdir()
            cue.write_bytes(b"Existing user CUE")

    queue = EncodingQueue()
    try:
        result = ExtractionJob(
            plan,
            drive,
            CancellationToken(),
            ExtractionProgress(plan, create_existing_cue),
            encoding_queue=queue,
        ).run()
        assert result.phase == JobPhase.FAILED
        assert cue.read_bytes() == b"Existing user CUE"
        assert not result.outputs and not result.cue_sheets
        assert not list(cue.parent.glob("*.flac"))
        assert len(result.retained_audio) == 1
        source = result.retained_audio[0].read_bytes()
        cue.unlink()
        queue.retry(result.encoding_tasks[0])
        retried = queue.wait(result.encoding_tasks, CancellationToken())[0]
        assert retried.status == EncodingStatus.COMPLETE and not retried.error
        assert cue.is_file() and decode(retried.request.destination) == source
        assert not result.retained_audio[0].exists()
    finally:
        queue.close()
