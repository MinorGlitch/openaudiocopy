"""Gain is applied once to PCM, shared by codecs and recalculated after repair."""

from dataclasses import replace
from pathlib import Path

import pytest
from core.test_normalization import NORMALIZE, reference_normalize
from core.test_selected_extraction import PCM, indexed_drive, read_wave
from fixtures.ctdb.repair.helpers import ORIGINAL
from test_ctdb_repair_integration import setup_repair

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.publication import Publications
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.logfile import read_report

from .helpers import decode


def test_multiple_presets_and_retry_use_normalized_pcm_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = indexed_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        normalization=NORMALIZE,
        encodings=(
            OutputPreset(identifier="archive"),
            OutputPreset(identifier="portable"),
        ),
        keep_wave=True,
    )
    publish = Publications.finish
    failing = True

    def publication(
        self: Publications, identifier: str, token: CancellationToken
    ) -> tuple[Path, ...]:
        if failing:
            raise OSError("Synthetic encoder publication failure")
        return publish(self, identifier, token)

    monkeypatch.setattr(Publications, "finish", publication)
    queue = EncodingQueue()
    try:
        result = ExtractionJob(
            plan, drive, CancellationToken(), encoding_queue=queue
        ).run()
        assert result.phase == JobPhase.FAILED and len(result.outputs) == 1
        file = plan.output.files[0]
        raw = b"".join(PCM[s.source.start * 4 : s.source.end * 4] for s in file.spans)
        expected = reference_normalize(raw)
        assert read_wave(result.outputs[0].path) == expected
        assert result.retained_audio[0].read_bytes() == expected
        failing = False
        for identifier in result.encoding_tasks:
            queue.retry(identifier)
        completed = queue.wait(result.encoding_tasks, CancellationToken())
        assert all(item.status == EncodingStatus.COMPLETE for item in completed)
        for item in completed:
            assert decode(item.request.destination) == expected
            assert item.request.artifact.processing == result.outputs[0].processing
    finally:
        queue.close()


@pytest.mark.parametrize("mode", [OutputMode.TRACKS, OutputMode.IMAGE])
def test_repair_recomputes_gain_and_preserves_original_reads(
    tmp_path: Path, mode: OutputMode
) -> None:
    proposal = setup_repair(tmp_path, mode)
    # Render repair with output normalization enabled. Verification still sees raw PCM.
    proposal = replace(
        proposal,
        context=replace(
            proposal.context,
            plan=replace(proposal.context.plan, normalization=NORMALIZE),
        ),
    )
    original_log = proposal.context.original.log_path
    assert original_log is not None
    prefix = read_report(original_log)
    outcome = apply_repair(proposal, CancellationToken())
    assert outcome.log_path is not None
    for file, output in zip(
        proposal.context.plan.output.files, outcome.outputs, strict=True
    ):
        raw = b"".join(
            ORIGINAL[s.source.start * 4 : s.source.end * 4] for s in file.spans
        )
        assert read_wave(output.path) == reference_normalize(raw)
        assert output.processing is not None
    assert read_report(outcome.log_path).startswith(prefix)
    assert "Normalization was recalculated" in read_report(outcome.log_path)
