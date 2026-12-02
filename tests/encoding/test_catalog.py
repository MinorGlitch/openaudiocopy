"""Processed PCM reaches each codec and is processed identically after repair."""

from pathlib import Path

import pytest
from support.audio import read_wave
from support.ctdb_repair import ORIGINAL, setup_repair
from support.encoding import decode
from support.extraction_jobs import run_extraction
from support.indexed_disc import PCM, indexed_drive
from support.oracles.processing import reference_fade

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.outputs.logfile import read_report


def test_catalog_multiple_presets_receive_identical_faded_pcm(tmp_path: Path) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {1: "First", 2: "Second"},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(),
        encodings=(
            OutputPreset(identifier="archive"),
            OutputPreset(identifier="portable", folder="Portable"),
        ),
        keep_wave=True,
        tags=AudioTags(values=(("COMMENT", "A"), ("COMMENT", "B"))),
    )
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == 6 and not result.retained_audio
    for output in result.outputs:
        file = next(
            f for f in plan.output.files if f.filename == output.source_filename
        )
        expected = reference_fade(
            b"".join(PCM[s.source.start * 4 : s.source.end * 4] for s in file.spans),
            88200,
            88200,
        )
        assert (
            decode(output.path)
            if output.path.suffix == ".flac"
            else read_wave(output.path)
        ) == expected
        if output.path.suffix == ".flac":
            tags = read_metadata(output.path).tags
            assert ("COMMENT", "A") in tags and ("COMMENT", "B") in tags
            assert (
                "TITLE",
                "First" if file.spans[0].track_number == 1 else "Second",
            ) in tags


def test_repair_passes_source_checksums_before_fading_output(tmp_path: Path) -> None:
    # Existing independently frozen parity covers both complete short tracks.
    proposal = setup_repair(
        tmp_path, OutputMode.CATALOG, catalog=CatalogSettings(0, 15, 2, 2)
    )
    before = proposal.context.original
    outcome = apply_repair(proposal, CancellationToken())
    assert outcome.log_path is not None
    for file, output in zip(
        proposal.context.plan.output.files, outcome.outputs, strict=True
    ):
        raw = b"".join(
            ORIGINAL[s.source.start * 4 : s.source.end * 4] for s in file.spans
        )
        assert read_wave(output.path) == reference_fade(raw, 88200, 88200)
    assert proposal.context.original == before
    assert "Source Copy CRC" in read_report(outcome.log_path)


def test_catalog_encoder_retry_uses_already_processed_pcm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openaudiocopy.encoding.model import EncodingStatus
    from openaudiocopy.encoding.publication import Publications
    from openaudiocopy.encoding.queue import EncodingQueue

    source = indexed_drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        output_mode=OutputMode.CATALOG,
        catalog=CatalogSettings(),
        encodings=(OutputPreset(),),
    )
    original_publish = Publications.finish
    fail = True

    def publish(
        self: Publications, identifier: str, token: CancellationToken
    ) -> tuple[Path, ...]:
        if fail:
            raise OSError("Synthetic encoder publication failure")
        return original_publish(self, identifier, token)

    monkeypatch.setattr(Publications, "finish", publish)
    queue = EncodingQueue()
    try:
        result = ExtractionJob(
            plan, source, CancellationToken(), encoding_queue=queue
        ).run()
        assert result.phase == JobPhase.FAILED and not result.outputs
        (retained,) = result.retained_audio
        span = plan.output.files[0].spans[0].source
        expected = reference_fade(PCM[span.start * 4 : span.end * 4], 88200, 88200)
        assert retained.read_bytes() == expected
        (failed,) = queue.snapshots(result.encoding_tasks)
        assert failed.status == EncodingStatus.FAILED
        fail = False
        queue.retry(failed.identifier)
        (completed,) = queue.wait(result.encoding_tasks, CancellationToken())
        assert completed.status == EncodingStatus.COMPLETE and not completed.error
        assert decode(completed.request.destination) == expected
        assert not retained.exists()
    finally:
        queue.close()
