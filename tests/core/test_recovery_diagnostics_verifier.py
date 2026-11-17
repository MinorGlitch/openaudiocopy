"""The shared recovery boundary emits diagnostics without changing results."""

import logging
import random

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.alignment import align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def test_shared_recovery_diagnostics_keep_result_and_cancel_state(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pcm = random.Random(907).randbytes(80 * 4)
    blocks = [
        ReadBlock("diagnostic", SectorAddress(0), pcm, i + 1, True) for i in range(3)
    ]
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(80))
    candidates = [
        align_read(block, wanted, None, 588, CancellationToken()) for block in blocks
    ]
    assert all(candidate is not None for candidate in candidates)
    candidates = [candidate for candidate in candidates if candidate is not None]
    caplog.set_level(
        logging.WARNING, logger="openaudiocopy.core.extraction.secure.checks"
    )
    baseline = check_recovery(
        blocks,
        candidates,
        wanted,
        None,
        CancellationToken(),
        required=2,
        align_reads=False,
    )
    caplog.set_level(
        logging.DEBUG, logger="openaudiocopy.core.extraction.secure.checks"
    )
    actual = check_recovery(
        blocks,
        candidates,
        wanted,
        None,
        CancellationToken(),
        required=2,
        align_reads=False,
    )
    assert actual == baseline and actual.agreement.pcm == pcm
    records = [r.__dict__ for r in caplog.records if hasattr(r, "read_event")]
    assert [record["read_event"] for record in records] == [
        "recovery_check_started",
        "recovery_check_completed",
    ]
    assert records[-1]["observations"] == 3
    assert records[-1]["source_start_frame"] == wanted.start
    assert records[-1]["source_end_frame"] == wanted.end
    assert records[-1]["unresolved_frames"] == 0
    assert records[-1]["elapsed_seconds"] >= 0
    assert records[-1]["cpu_seconds"] >= 0

    caplog.clear()
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        check_recovery(
            blocks, candidates, wanted, None, cancel, required=2, align_reads=False
        )
    records = [r.__dict__ for r in caplog.records if hasattr(r, "read_event")]
    assert [record["read_event"] for record in records] == [
        "recovery_check_started",
        "recovery_check_interrupted",
    ]
    assert records[-1]["error_code"] == "JobCancelled"
    assert all(block.pcm == pcm for block in blocks)
