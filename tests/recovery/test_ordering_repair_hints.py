"""Only Copy ordering evidence, corrected and clipped, becomes repair hints."""

from dataclasses import replace
from pathlib import Path

import pytest
from fixtures.ctdb.repair.helpers import drive, response
from recovery.jobs import start_job
from recovery.test_erasure_recovery_verifier import OfflineTransport
from recovery.test_ordering_conflicts_lifecycle import _collected
from recovery.test_saved_portions import _range

from openaudiocopy.application.repair_prepare import prepare_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassResult, PassStatus
from openaudiocopy.core.models.audio import MissingSamples
from openaudiocopy.core.models.database_recovery import DatabaseRecovery
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.recovery import RecoveryReport
from openaudiocopy.core.models.units import SampleFrameOffset
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode, ResourceClient


@pytest.mark.parametrize("correction", [-113, 0, 113])
def test_copy_ordering_hints_use_corrected_track_bounds_and_ignore_test(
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
    original = start_job(plan, source, token)
    assert original.phase == JobPhase.COMPLETED
    first = original.tracks[0]
    copied = first.pass_result(ReadPass.COPY)
    assert copied is not None
    end = plan.read_range(plan.tracks[0]).end
    raw = SampleFrameOffset(correction)
    copy_report = replace(
        copied.recovery,
        conflicting_read_ranges=(_range(60, 61).shifted(raw),),
        conflicting_order_ranges=(
            _range(-10, 20).shifted(raw),
            _range(end - 10, end + 10).shifted(raw),
        ),
    )
    tested = PassResult(
        kind=ReadPass.TEST,
        status=PassStatus.COMPLETE,
        recovery=RecoveryReport(
            conflicting_order_ranges=(_range(100, 101).shifted(raw),),
        ),
    )
    result = replace(
        original,
        tracks=(
            replace(first, passes=(tested, replace(copied, recovery=copy_report))),
            *original.tracks[1:],
        ),
        database_recovery=(
            DatabaseRecovery(
                "Failed",
                "Earlier collection did not publish",
                reads=(
                    _collected(
                        RecoveryReport(
                            conflicting_order_ranges=(_range(50, 51).shifted(raw),),
                        )
                    ),
                ),
            ),
        ),
    )
    provider = CTDBProvider(
        ResourceClient(OfflineTransport(), ResponseCache(tmp_path / "cache.sqlite"))
    )
    context = prepare_repair(plan, result, provider, FetchMode.OFFLINE, token)

    assert context.erasures == (_range(60, 61),)
    assert context.uncertain == (
        _range(0, 20),
        _range(50, 51),
        _range(60, 61),
        _range(end - 10, end),
    )
    assert context.original.tracks[0].pass_result(ReadPass.TEST) == tested
    assert context.original.tracks[0].pass_result(ReadPass.COPY) == replace(
        copied, recovery=copy_report
    )
