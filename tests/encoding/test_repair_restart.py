"""Repair completion survives the dialog and preserves original read results."""

from collections.abc import Callable
from pathlib import Path

import pytest
from external.test_accuraterip_provider import Transport
from extraction_jobs import start_job
from fixtures.ctdb.repair.helpers import ORIGINAL, RECOVERY, drive, response

from openaudiocopy.application.repair_apply import apply_repair
from openaudiocopy.application.repair_prepare import assess_repair, prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.playlist import PlaylistSettings
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.encoding.adapter import EncoderIdentity
from openaudiocopy.encoding.flac import FlacAdapter, encode_flac
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.outputs.logfile import read_report

from .helpers import decode


def test_repair_encoders_and_final_commit_resume_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = drive()
    xml = tmp_path / "ctdb.xml"
    xml.write_bytes(response())
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False, use_ctdb=True, allow_ctdb_repair=True
        ),
        ctdb_file=xml,
        create_cue=True,
        encodings=(OutputPreset(),),
        playlist=PlaylistSettings(enabled=True),
    )
    original = start_job(plan, source, CancellationToken())
    assert original.log_path is not None
    before = original.log_path.read_bytes()
    assert len(original.playlists) == 1
    playlist_bytes = original.playlists[0].read_bytes()
    provider = CTDBProvider(
        ResourceClient(
            Transport(Response(200, RECOVERY)),
            ResponseCache(tmp_path / "cache.sqlite3"),
        )
    )
    context = prepare_repair(
        plan, original, provider, FetchMode.ONLINE, CancellationToken()
    )
    proposal = assess_repair(
        context, 42, provider, FetchMode.ONLINE, CancellationToken()
    )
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
    ) -> CodecValidation:
        if failed:
            raise OSError("Encoder temporarily unavailable")
        return encode_flac(
            source, destination, expected, tags, preset, identity, cancel, progress
        )

    monkeypatch.setattr(FlacAdapter, "encode", staticmethod(encode))
    database = tmp_path / "private" / "queue.sqlite3"
    queue = EncodingQueue(database=database)
    try:
        with pytest.raises(ValueError, match="temporarily unavailable"):
            apply_repair(proposal, CancellationToken(), queue=queue)
        assert original.log_path.read_bytes() == before
        assert original.playlists[0].read_bytes() == playlist_bytes
    finally:
        queue.close()
    failed = False
    queue = EncodingQueue(database=database)
    try:
        identifiers = tuple(item.identifier for item in queue.snapshots())
        assert len(identifiers) == 2
        for identifier in identifiers:
            queue.retry(identifier)
        finished = queue.wait(identifiers, CancellationToken())
        assert all(
            item.status == EncodingStatus.COMPLETE and not item.error
            for item in finished
        ), finished
        assert b"".join(decode(item.path) for item in original.outputs) == ORIGINAL
        assert original.log_path.read_bytes().startswith(before)
        assert original.playlists[0].read_bytes() == playlist_bytes
        assert "CTDB repair" in read_report(original.log_path)
        assert not context.source.path.exists()
        assert not tuple(plan.output_directory.glob(".repair-stage-*"))
    finally:
        queue.close()
