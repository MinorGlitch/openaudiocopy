"""Only Copy suspicious positions, corrected and clipped, become repair hints."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.ctdb_repair import (
    DISC,
    ORIGINAL,
    drive,
    recovery,
    refuse_offline_request,
    response,
)
from support.extraction_jobs import run_extraction
from support.http import ScriptedTransport

from openaudiocopy.application.repair_prepare import prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.samples import PcmBlock
from openaudiocopy.core.jobs.model import JobPhase, PassResult, PassStatus
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryReport, RecoveryStatus
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.repair.ctdb.analysis import analyze, plan_at_offset
from openaudiocopy.core.repair.ctdb.patch import AudioPatch
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode, ResourceClient


def _range(start: int, end: int) -> SampleRange:
    return SampleRange(SampleFramePosition(start), SampleFramePosition(end))


@pytest.mark.parametrize("correction", [-113, 0, 113])
def test_copy_suspicious_hints_use_corrected_track_bounds_and_ignore_test(
    tmp_path: Path, correction: int
) -> None:
    source = drive()
    local = tmp_path / "ctdb.xml"
    local.write_bytes(response())
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(
            use_accuraterip=False,
            use_ctdb=True,
            allow_ctdb_repair=True,
            read_offset_frames=SampleFrameOffset(correction),
            missing_samples=MissingSamples.PAD_SILENCE,
        ),
        ctdb_file=local,
    )
    token = CancellationToken()
    original = run_extraction(plan, source, token)
    assert original.phase == JobPhase.COMPLETED
    first = original.tracks[0]
    copied = first.pass_result(ReadPass.COPY)
    assert copied is not None
    end = plan.read_range(plan.tracks[0]).end
    raw = SampleFrameOffset(correction)
    copy_report = replace(
        copied.recovery,
        status=RecoveryStatus.SUSPICIOUS,
        suspicious_ranges=(
            _range(-10, 20).shifted(raw),
            _range(60, 61).shifted(raw),
            _range(end - 10, end + 10).shifted(raw),
        ),
    )
    tested = PassResult(
        kind=ReadPass.TEST,
        status=PassStatus.COMPLETE,
        recovery=RecoveryReport(
            status=RecoveryStatus.SUSPICIOUS,
            suspicious_ranges=(_range(100, 101).shifted(raw),),
        ),
    )
    result = replace(
        original,
        tracks=(
            replace(first, passes=(tested, replace(copied, recovery=copy_report))),
            *original.tracks[1:],
        ),
    )
    provider = CTDBProvider(
        ResourceClient(
            ScriptedTransport(refuse_offline_request),
            ResponseCache(tmp_path / "cache.sqlite"),
        )
    )
    context = prepare_repair(plan, result, provider, FetchMode.OFFLINE, token)

    expected = (_range(0, 20), _range(60, 61), _range(end - 10, end))
    assert context.erasures == expected
    assert context.uncertain == expected
    assert context.original.tracks[0].pass_result(ReadPass.TEST) == tested
    assert context.original.tracks[0].pass_result(ReadPass.COPY) == replace(
        copied, recovery=copy_report
    )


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
