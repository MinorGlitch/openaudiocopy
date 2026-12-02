"""Trimmed PCM is shared across codecs, retry and CTDB repair publication."""

from pathlib import Path

import pytest
from support.audio import read_wave
from support.ctdb_repair import ORIGINAL, RECOVERY, damage, drive, response
from support.encoding import decode
from support.extraction_jobs import run_extraction
from support.http import ScriptedTransport
from support.indexed_disc import interval
from support.oracles.processing import reference_trim
from support.silence_trimming import PCM, trim_drive

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.catalog import CatalogSettings
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.publication import Publications
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.logfile import read_report


@pytest.mark.parametrize("mode", list(OutputMode))
@pytest.mark.parametrize("compressed", [False, True])
def test_trimmed_extraction_and_repair_preserve_source_checksums(
    tmp_path: Path, mode: OutputMode, compressed: bool
) -> None:
    # Only alter excluded boundary sectors; the frozen CTDB reference is unchanged.
    clean = bytes(2 * 2352) + ORIGINAL[2 * 2352 : -2 * 2352] + bytes(2 * 2352)
    damaged = bytes(2 * 2352) + damage()[2 * 2352 : -2 * 2352] + bytes(2 * 2352)
    source = drive(damaged)
    local = tmp_path / "ctdb.xml"
    local.write_bytes(response())
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False, use_ctdb=True, allow_ctdb_repair=True
        ),
        trim_silence=True,
        ctdb_file=local,
        output_mode=mode,
        catalog=CatalogSettings(0, 9999, 0, 0) if mode == OutputMode.CATALOG else None,
        selection=interval(0, 133) if mode == OutputMode.RANGE else None,
        encodings=(OutputPreset(),) if compressed else (),
    )
    original = run_extraction(plan, source, CancellationToken())
    assert original.phase == JobPhase.COMPLETED, original.failure
    assert original.repair_audio and original.log_path
    prefix = read_report(original.log_path)
    reads = tuple(t.passes for t in original.tracks)
    provider = CTDBProvider(
        ResourceClient(
            ScriptedTransport(Response(200, RECOVERY)),
            ResponseCache(tmp_path / "cache.sqlite"),
        )
    )
    token = CancellationToken()
    proposal = assess_repair(
        prepare_repair(plan, original, provider, FetchMode.ONLINE, token),
        42,
        provider,
        FetchMode.ONLINE,
        token,
    )
    outcome = apply_repair(proposal, token)
    assert outcome.log_path is not None
    assert tuple(t.passes for t in original.tracks) == reads
    assert read_report(outcome.log_path).startswith(prefix)
    for file, output in zip(plan.output.files, outcome.outputs, strict=True):
        raw = b"".join(clean[s.source.start * 4 : s.source.end * 4] for s in file.spans)
        expected = reference_trim(raw)[0] if plan.effective_trim else raw
        assert (
            decode(output.path) if compressed else read_wave(output.path)
        ) == expected
        assert output.processing and output.processing.trim.frames == len(expected) // 4
    assert not proposal.context.source.path.exists()


def test_retry_uses_retained_length_without_a_second_trim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = trim_drive()
    plan = make_plan(
        source.info,
        source.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False),
        trim_silence=True,
        encodings=(
            OutputPreset(identifier="archive"),
            OutputPreset(identifier="portable", folder="Portable"),
        ),
    )
    original_publish = Publications.finish
    fail = True

    def publish(
        self: Publications, identifier: str, cancel: CancellationToken
    ) -> tuple[Path, ...]:
        if fail:
            raise OSError("Synthetic publication failure")
        return original_publish(self, identifier, cancel)

    monkeypatch.setattr(Publications, "finish", publish)
    queue = EncodingQueue()
    try:
        result = ExtractionJob(
            plan, source, CancellationToken(), encoding_queue=queue
        ).run()
        assert result.phase == JobPhase.FAILED and len(result.retained_audio) == 1
        expected = reference_trim(PCM)[0]
        assert result.retained_audio[0].read_bytes() == expected
        fail = False
        for identifier in result.encoding_tasks:
            queue.retry(identifier)
        for item in queue.wait(result.encoding_tasks, CancellationToken()):
            assert item.status == EncodingStatus.COMPLETE
            assert decode(item.request.destination) == expected
            assert (
                item.request.source.processing
                and item.request.source.processing.trim.leading_frames == 2 * 588
            )
    finally:
        queue.close()
