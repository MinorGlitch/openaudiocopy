"""Encoding consumes the same corrected PCM and track checksums as WAV output."""

import wave
from dataclasses import replace
from pathlib import Path

import pytest
from support.encoding import PNG, decode
from support.extraction_jobs import run_extraction, saved_manifest
from support.outputs import image_drive, parse_cue

from openaudiocopy.application.extraction import extraction_service
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, JobProgress
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.audio import GapPolicy, MissingSamples
from openaudiocopy.core.models.encoding import (
    AudioTags,
    FlacSettings,
    OutputPreset,
    front_cover,
)
from openaudiocopy.core.models.output import AlbumMetadata, OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import SampleFrameOffset, SectorCount
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import demonstration_drive
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.publication import Publications
from openaudiocopy.encoding.queue import EncodingQueue


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_repeated_metadata_survives_album_and_track_merge(
    tmp_path: Path, mode: OutputMode
) -> None:
    drive = image_drive()
    inherited = (
        ("GENRE", "Classical"),
        ("GENRE", "Opera"),
        ("COMMENT", "First note"),
        ("COMMENT", "Second note"),
        ("COMMENT", "First note"),
        ("COMMENT", ""),
        ("COMPOSER", "Album composer A"),
        ("COMPOSER", "Album composer B"),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "First track", 2: "Second track"},
        tmp_path,
        output_mode=mode,
        album=AlbumMetadata(title="Album title", performer="Album artist"),
        performers={1: "Track artist"},
        composers={1: "Track composer"},
        encodings=(OutputPreset(),),
        keep_wave=True,
        tags=AudioTags(
            values=inherited + (("TITLE", "Stale title"), ("ALBUM", "Stale album")),
            pictures=front_cover(PNG),
        ),
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    for output in result.outputs:
        if output.path.suffix != ".flac":
            continue
        metadata = read_metadata(output.path)
        assert (
            tuple(pair for pair in metadata.tags if pair[0] in {"GENRE", "COMMENT"})
            == inherited[:6]
        )
        first_track = mode == OutputMode.TRACKS and output.track_numbers == (1,)
        assert tuple(pair for pair in metadata.tags if pair[0] == "COMPOSER") == (
            (("COMPOSER", "Track composer"),) if first_track else inherited[6:]
        )
        assert ("ALBUM", "Album title") in metadata.tags
        assert not any(value.startswith("Stale") for _, value in metadata.tags)
        assert metadata.pictures == (PNG,)
        original = next(
            item
            for item in result.outputs
            if item.path.suffix == ".wav" and item.track_numbers == output.track_numbers
        )
        with wave.open(str(original.path), "rb") as stream:
            assert decode(output.path) == stream.readframes(stream.getnframes())


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
@pytest.mark.parametrize("policy", list(GapPolicy))
@pytest.mark.parametrize("offset", [-7, 9])
def test_multiple_presets_preserve_corrected_pcm_checksums_and_cue(
    tmp_path: Path,
    mode: OutputMode,
    policy: GapPolicy,
    offset: int,
) -> None:
    drive = image_drive()
    presets = (
        OutputPreset(identifier="archive", settings=FlacSettings(8)),
        OutputPreset(identifier="fast", settings=FlacSettings(0), folder="fast"),
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            gap_policy=policy,
            read_offset_frames=SampleFrameOffset(offset),
            read_sectors=SectorCount(1 if offset < 0 else 7),
            read_mode=ReadMode.SECURE if offset < 0 else ReadMode.SEQUENTIAL,
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        output_mode=mode,
        create_cue=True,
        encodings=presets,
        keep_wave=True,
        encoding_workers=2,
    )
    events: list[JobProgress] = []
    result = run_extraction(plan, drive, CancellationToken(), events.append)
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert not result.retained_audio
    waves = [f for f in result.outputs if f.path.suffix == ".wav"]
    encoded = [f for f in result.outputs if f.path.suffix == ".flac"]
    assert len(encoded) == 2 * len(waves)
    for original in waves:
        with wave.open(str(original.path), "rb") as stream:
            pcm = stream.readframes(stream.getnframes())
        matching = [f for f in encoded if f.track_numbers == original.track_numbers]
        assert len(matching) == 2
        for item in matching:
            assert decode(item.path) == pcm
            assert item.digest == original.digest
            assert item.encoder_version == "flac 1.5.0" and item.encoder_sha256
    # One sheet per folder: the first preset's beside the kept WAV files, and
    # the additional preset's in its own folder.
    assert len(result.cue_sheets) == 2 * len(plan.output.cue_sheets)
    for cue in result.cue_sheets:
        for _track, _index, filename, _position in parse_cue(cue.read_text()):
            assert (cue.parent / filename).is_file()
    assert events[-1].work_done == events[-1].work_total
    assert result.directory is not None
    manifest = saved_manifest(result)
    assert len(manifest["result"]["outputs"]) == len(result.outputs)


def test_encoded_image_preserves_successful_accuraterip_results(tmp_path: Path) -> None:
    drive = demonstration_drive(read_latency=0)
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2, 3],
        {},
        tmp_path,
        ExtractionSettings(read_mode=ReadMode.SECURE),
        accuraterip_file=Path("tests/fixtures/accuraterip/virtual-disc.bin"),
        output_mode=OutputMode.IMAGE,
        encodings=(OutputPreset(),),
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == len(result.cue_sheets) == 1
    assert all(
        t.accuraterip.status == VerificationStatus.VERIFIED for t in result.tracks
    )
    assert all(t.output_checked and t.file_range is not None for t in result.tracks)
    assert not list(tmp_path.rglob("*.wav")) and not result.retained_audio


def test_cue_publication_failure_keeps_valid_output_and_retries_only_finalization(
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
    original_publish = Publications.finish

    def publish(
        self: Publications,
        identifier: str,
        cancel: CancellationToken,
    ) -> tuple[Path, ...]:
        if fail and identifier.startswith("cue:"):
            raise OSError("Synthetic CUE failure")
        return original_publish(self, identifier, cancel)

    monkeypatch.setattr(Publications, "finish", publish)
    queue = EncodingQueue()
    try:
        result = ExtractionJob(
            plan, drive, CancellationToken(), encoding_queue=queue
        ).run()
        assert result.phase == JobPhase.FAILED
        assert len(result.outputs) == 2 and not result.cue_sheets
        assert result.retained_audio
        previous = {item.path: item.path.read_bytes() for item in result.outputs}
        failed = [s for s in queue.snapshots() if s.error]
        assert failed and all(s.status == EncodingStatus.COMPLETE for s in failed)
        fail = False
        for task in failed:
            queue.retry(task.identifier)
        completed = queue.wait(result.encoding_tasks, CancellationToken())
        assert all(
            s.status == EncodingStatus.COMPLETE and not s.error for s in completed
        )
        assert all(path.read_bytes() == data for path, data in previous.items())
        assert list(tmp_path.rglob("*.cue")) and not list(tmp_path.rglob("*.pcm"))
    finally:
        queue.close()


def test_cancel_during_image_read_removes_unsubmitted_partial_pcm(
    tmp_path: Path,
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=OutputMode.IMAGE,
        encodings=(OutputPreset(),),
    )
    token = CancellationToken()

    def stop(event: JobProgress) -> None:
        if event.phase == JobPhase.READING and event.track_number == 2:
            token.cancel()

    result = run_extraction(plan, drive, token, stop)
    assert result.phase == JobPhase.CANCELLED
    assert not result.outputs and not result.retained_audio
    assert not list(tmp_path.rglob("*.pcm"))


def test_missing_encoder_fails_before_opening_drive_or_creating_public_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = image_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
    )
    plan = replace(
        plan, encodings=(OutputPreset(executable=str(tmp_path / "missing")),)
    )

    def no_reads(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Missing encoder must fail before opening the drive")

    monkeypatch.setattr(drive, "open", no_reads)
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.FAILED and result.directory is None
    assert not [p for p in tmp_path.iterdir() if not p.name.startswith(".")]
    assert not list(tmp_path.rglob("*.wav"))
    assert not list(tmp_path.rglob("*.flac"))
    with extraction_service(plan) as tasks:
        task = tasks.store.load(plan.job_id)
        assert task.result == result
        tasks.discard(plan.job_id)
    assert not list(tmp_path.rglob("*.pcm"))
