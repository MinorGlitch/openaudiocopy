from dataclasses import replace
from pathlib import Path

from support.codecs import decode
from support.outputs import image_drive

from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.emphasis import DiscEmphasis, Emphasis
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.pcm.emphasis import EmphasisProcessor
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding.planning import extraction_encoding
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.report import result_text


def test_original_and_corrected_image_share_read_checksums(tmp_path: Path) -> None:
    original = image_drive()
    drive = original.with_layout(
        replace(
            original.layout,
            tracks=(
                replace(original.layout.tracks[0], emphasis=DiscEmphasis(toc=True)),
                original.layout.tracks[1],
            ),
        )
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        output_mode=OutputMode.IMAGE,
        create_cue=True,
        encodings=(
            OutputPreset(identifier="archive"),
            OutputPreset(identifier="listening", deemphasis=True, folder="Listening"),
        ),
    )
    queue = EncodingQueue(database=tmp_path / "queue.sqlite")
    cancel = CancellationToken()
    try:
        result = ExtractionJob(plan, drive, cancel, encoding_queue=queue).run()
        assert result.phase == JobPhase.COMPLETED, result.failure
        tasks = queue.snapshots()
        assert len(tasks) == 2
        archive = next(t for t in tasks if t.request.preset.identifier == "archive")
        listening = next(t for t in tasks if t.request.preset.identifier == "listening")
        raw = decode(archive.request.destination)
        mapping = extraction_encoding(plan).metadata[0].emphasis
        assert {r.status for r in mapping} == {Emphasis.PRESENT, Emphasis.ABSENT}
        processor = EmphasisProcessor(mapping, len(raw) // 4, cancel)
        assert decode(listening.request.destination) == processor.process(raw)
        assert archive.request.source.digest == listening.request.source.digest
        assert (
            listening.validation is not None and listening.validation.deemphasis_applied
        )
        assert (
            archive.validation is not None and not archive.validation.deemphasis_applied
        )
        # A bare job reports the log path; the application layer publishes it.
        assert result.log_path is not None
        assert (
            "Test/Copy CRCs and database verification describe the original audio"
            in result_text(result)
        )
        assert (
            "FLAGS PRE"
            in (
                archive.request.destination.parent
                / archive.request.companions[0].filename
            ).read_text()
        )
        assert (
            "FLAGS PRE"
            not in (
                listening.request.destination.parent
                / listening.request.companions[0].filename
            ).read_text()
        )
        assert all(
            r.status != Emphasis.PRESENT
            for r in FileSource.inspect(listening.request.destination).emphasis_regions(
                cancel
            )
        )
        saved_ids = tuple(t.identifier for t in tasks)
    finally:
        queue.close()
    reopened = EncodingQueue(database=tmp_path / "queue.sqlite")
    try:
        tasks = reopened.snapshots(saved_ids)
        assert any(t.validation and t.validation.deemphasis_applied for t in tasks)
        assert all(t.request.emphasis for t in tasks)
    finally:
        reopened.close()
