"""Repair hint priority cannot reduce required independent coverage."""

import hashlib
import time
from pathlib import Path

import pytest
from core.test_ctdb_prioritized_hints import _range, prepared
from fixtures.ctdb.repair.helpers import DISC, ORIGINAL, RECOVERY, drive, response
from recovery.test_erasure_recovery_verifier import OfflineTransport

from openaudiocopy.application.recovery.candidates import CandidateAudio
from openaudiocopy.application.recovery.verification import check_candidate
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.units import SampleFramePosition
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.external.cache import CachedResponse, ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient


@pytest.mark.parametrize("outside_window", [False, True])
def test_precise_repair_still_requires_coverage_of_broad_ordering_uncertainty(
    tmp_path: Path, outside_window: bool
) -> None:
    _, _, damaged, precise, broad = prepared()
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
        ctdb_file=local,
    )
    original = JobResult(
        job_id=plan.job_id,
        phase=JobPhase.FAILED,
        virtual_source=True,
        tracks=(),
        directory=plan.output_directory,
    )
    path = tmp_path / "candidate.pcm"
    path.write_bytes(damaged)
    candidate = CandidateAudio(
        source=RepairAudio(
            path, _range(0, DISC.frames), hashlib.sha256(damaged).hexdigest()
        ),
        uncertain=(*precise, *broad, *((_range(100, 101),) if outside_window else ())),
        erasures=precise,
        warnings=(),
        reads=(),
    )
    cache = ResponseCache(tmp_path / "cache.sqlite")
    cache.save(
        "ctdb-recovery-v1",
        "http://p.cuetools.net/42",
        CachedResponse(Response(200, RECOVERY), time.time()),
    )
    provider = CTDBProvider(ResourceClient(OfflineTransport(), cache))
    token = CancellationToken()
    if outside_window:
        with pytest.raises(ValueError, match="outside a database checksum window"):
            check_candidate(
                plan, original, candidate, None, provider, FetchMode.OFFLINE, token
            )
    else:
        result = check_candidate(
            plan, original, candidate, None, provider, FetchMode.OFFLINE, token
        )
        assert result.repair is not None
        assert len(result.repair.repair.corrections) == 9
        corrected = AudioPatch(result.repair.repair).apply(
            PcmBlock(SampleFramePosition(0), damaged, True)
        )
        assert corrected.pcm == ORIGINAL
    assert path.read_bytes() == damaged
    assert original.outputs == ()
