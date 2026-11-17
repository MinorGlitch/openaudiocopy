"""Independent restart, offset, and publication checks for hinted CTDB repair."""

import json
import time
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from core.test_secure_reader import LOW
from fixtures.ctdb.repair.helpers import (
    DISC,
    ORIGINAL,
    RECOVERY,
    drive,
    recovery,
    response,
)
from recovery.jobs import recover_job, start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.core.models.recovery import ReadMode
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.repair.ctdb.analysis import analyze, plan_at_offset
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.external.cache import CachedResponse, ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Request, Response
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.persistence.records import RecordCodec


class OfflineTransport:
    def send(self, request: Request, cancel: CancellationToken) -> Response:
        pytest.fail(f"Offline recovery attempted a network request: {request.url}")


@pytest.mark.parametrize("correction", [-113, 0, 113])
def test_failed_job_erasure_repair_survives_restart_and_fixed_read_offset(
    tmp_path: Path,
    correction: int,
) -> None:
    positions = tuple(5880 + 23 + index * 5880 for index in range(9))
    damaged = bytearray(ORIGINAL)
    for frame in positions:
        damaged[frame * 4] ^= 1
    source = VirtualDrive(
        drive().layout,
        MemoryPcm(bytes(damaged)),
        faults=tuple(
            ReadFault(
                call,
                FaultKind.C2_ERROR,
                c2_masks=tuple((frame, 0xF) for frame in positions[:2]),
                disc_relative=True,
            )
            for call in range(1, 1000)
        ),
    )
    local = tmp_path / "ctdb.xml"
    local.write_bytes(response())
    cache = ResponseCache(tmp_path / "cache.sqlite")
    provider = CTDBProvider(ResourceClient(OfflineTransport(), cache))
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            read_sectors=SectorCount(32),
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
            read_mode=ReadMode.SECURE,
            secure=replace(LOW, use_c2=True, align_reads=False),
            use_accuraterip=False,
            use_ctdb=True,
            allow_ctdb_repair=True,
        ),
        ctdb_file=local,
        output_mode=OutputMode.IMAGE,
    )
    token = CancellationToken()
    previous = start_job(plan, source, token)
    assert previous.phase == JobPhase.FAILED
    codec = RecordCodec(JobResult)
    previous = codec.decode(codec.encode(previous), JobResult)

    if correction == 0:
        unavailable = recover_job(
            plan,
            source,
            token,
            lambda _: None,
            accuraterip=None,
            ctdb=provider,
            mode=FetchMode.OFFLINE,
        ).result
        failed = unavailable.database_recovery[-1]
        assert not failed.completed
        assert "No usable cached" in failed.detail
        assert unavailable.outputs == previous.outputs
        previous = codec.decode(codec.encode(unavailable), JobResult)

    cache.save(
        "ctdb-recovery-v1",
        "http://p.cuetools.net/42",
        CachedResponse(Response(200, RECOVERY), time.time()),
    )
    result = recover_job(
        plan,
        source,
        token,
        lambda _: None,
        accuraterip=None,
        ctdb=provider,
        mode=FetchMode.OFFLINE,
    ).result
    attempt = result.database_recovery[-1]
    assert attempt.completed, attempt.detail
    assert attempt.method == "CTDB"
    assert attempt.repair is not None
    assert len(attempt.repair.corrections) == 9
    assert attempt.repair.offset_frames == -correction
    expected_uncertain = tuple(
        SampleRange(
            SampleFramePosition(frame - correction),
            SampleFramePosition(frame - correction + 1),
        )
        for frame in positions[:2]
    )
    if correction:
        assert attempt.uncertain == expected_uncertain
    else:
        # Reused failed-read blocks may conservatively broaden uncertainty.
        assert all(
            any(
                span.start <= expected.start and span.end >= expected.end
                for span in attempt.uncertain
            )
            for expected in expected_uncertain
        )
    assert result.phase == JobPhase.FAILED
    assert result.before_database_recovery is not None
    assert result.before_database_recovery.tracks == previous.tracks
    with wave.open(str(result.outputs[0].path)) as stream:
        actual = stream.readframes(stream.getnframes())
    if correction > 0:
        expected = ORIGINAL[correction * 4 :] + bytes(correction * 4)
    elif correction < 0:
        expected = bytes(-correction * 4) + ORIGINAL[: correction * 4]
    else:
        expected = ORIGINAL
    assert actual == expected
    manifest = json.loads((plan.output_directory / plan.manifest_filename).read_text())
    assert manifest["result"]["before_database_recovery"]["phase"] == "Failed"
    assert manifest["result"]["database_recovery"][-1]["status"] == "Completed"


@pytest.mark.parametrize("offset", [-113, 113])
def test_offset_search_can_use_other_lanes_when_lane_zero_is_at_capacity(
    offset: int,
) -> None:
    if offset > 0:
        clean = bytes(offset * 4) + ORIGINAL[: -offset * 4]
    else:
        clean = ORIGINAL[-offset * 4 :] + bytes(-offset * 4)
    damaged = bytearray(clean)
    positions = tuple(5880 + index * 5880 + offset for index in range(9))
    for frame in positions:
        damaged[frame * 4] ^= 0x55
    audio = CTDBAccumulator(DISC)
    audio.update(0, bytes(damaged), observed=True)
    hints = tuple(
        SampleRange(SampleFramePosition(frame), SampleFramePosition(frame + 1))
        for frame in positions[:2]
    )
    token = CancellationToken()
    with pytest.raises(ValueError):
        plan_at_offset(audio, recovery(), offset, token)
    plan = analyze(audio, recovery(), token, erasures=hints)
    assert plan.offset_frames == offset
    assert len(plan.corrections) == 9
    block = PcmBlock(SampleFramePosition(0), bytes(damaged), True)
    assert AudioPatch(plan).apply(block).pcm == clean
