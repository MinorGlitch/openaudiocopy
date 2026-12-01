"""Refused discard preserves all inputs to a partially published file group."""

from pathlib import Path

import pytest
from support.encoding import decode
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.planning.plan import make_plan
from openaudiocopy.encoding import publication as encoding_publication
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue


@pytest.mark.parametrize("scope", ["task", "batch"])
def test_refused_discard_preserves_pending_image_cue_for_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    optical = image_drive()
    plan = make_plan(
        optical.info,
        optical.layout,
        [1, 2],
        {},
        tmp_path,
        encodings=(OutputPreset(),),
        output_mode=OutputMode.IMAGE,
    )
    database = tmp_path / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    original_place = encoding_publication.place

    def fail_cue(source: Path, destination: Path) -> None:
        if destination.suffix == ".cue":
            raise OSError("Interrupted before CUE publication")
        original_place(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(encoding_publication, "place", fail_cue)
        try:
            result = ExtractionJob(
                plan, optical, CancellationToken(), encoding_queue=queue
            ).run()
            assert result.phase == JobPhase.FAILED
        finally:
            queue.close()

    queue = EncodingQueue(database=database)
    try:
        (task,) = queue.snapshots()
        publication = queue.store.publication(task.identifier)
        assert publication is not None and not publication["complete"]
        # The image was moved into place; the CUE still waits where it was staged.
        staged = {Path(item["source"]) for item in publication["items"]}
        files = {
            path if path.exists() else Path(item["destination"])
            for item in publication["items"]
            for path in (Path(item["source"]),)
        }
        pending = {path: path.read_bytes() for path in files}
        assert any(path.suffix == ".cue" for path in files & staged)
        assert task.request.destination.exists()

        source = task.request.source.path
        original_pcm = source.read_bytes()
        retained = source.with_suffix(".retained")
        source.rename(retained)
        source.write_bytes(b"Unrelated replacement PCM")
        with pytest.raises(ValueError, match="Working PCM was replaced"):
            if scope == "task":
                queue.discard(task.identifier)
            else:
                assert task.request.batch_id is not None
                queue.discard_batch(task.request.batch_id)
        assert pending == {path: path.read_bytes() for path in files}
        assert queue.store.publication(task.identifier) == publication
        assert queue.snapshots() == (task,)
        assert source.read_bytes() == b"Unrelated replacement PCM"

        source.unlink()
        retained.rename(source)
    finally:
        queue.close()

    queue = EncodingQueue(database=database)
    try:
        queue.retry(task.identifier)
        (finished,) = queue.wait((task.identifier,), CancellationToken())
        assert finished.status == EncodingStatus.COMPLETE, finished.error
        assert not finished.error
        assert decode(task.request.destination) == original_pcm
        for item in publication["items"]:
            if Path(item["destination"]).suffix == ".cue":
                assert (
                    Path(item["destination"]).read_bytes()
                    == pending[Path(item["source"])]
                )
    finally:
        queue.close()
