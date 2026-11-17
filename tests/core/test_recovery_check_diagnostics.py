"""Live, overlap and saved-read callers share one measured recovery check."""

import logging

import pytest
from core.test_secure_reader import PCM

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import ReadBlock
from openaudiocopy.core.extraction.secure.alignment import align_read
from openaudiocopy.core.extraction.secure.checks import check_recovery
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
)


def test_diagnostic_mode_preserves_complete_recovery_result(
    caplog: pytest.LogCaptureFixture,
) -> None:
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    blocks = [
        ReadBlock("disc", SectorAddress(0), PCM[:2352], i, True) for i in range(1, 7)
    ]
    token = CancellationToken()
    candidates = [
        c for b in blocks if (c := align_read(b, wanted, None, 588, token)) is not None
    ]
    caplog.set_level(
        logging.WARNING, logger="openaudiocopy.core.extraction.secure.checks"
    )
    expected = check_recovery(blocks, candidates, wanted, None, token)
    caplog.set_level(
        logging.DEBUG, logger="openaudiocopy.core.extraction.secure.checks"
    )
    actual = check_recovery(blocks, candidates, wanted, None, token)
    assert actual == expected
    records = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", "").startswith("recovery_check_")
    ]
    assert [r["read_event"] for r in records] == [
        "recovery_check_started",
        "recovery_check_completed",
    ]
    assert records[-1]["observations"] == 6
    assert records[-1]["unresolved_frames"] == sum(
        s.frames for s in actual.agreement.unresolved
    )
    assert records[-1]["elapsed_seconds"] >= 0
    assert records[-1]["cpu_seconds"] >= 0


def test_cancelled_check_is_interrupted_not_completed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(
        logging.DEBUG, logger="openaudiocopy.core.extraction.secure.checks"
    )
    wanted = SampleRange(SampleFramePosition(0), SampleFramePosition(588))
    blocks = [
        ReadBlock("disc", SectorAddress(0), PCM[:2352], i, True) for i in range(1, 7)
    ]
    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        check_recovery(blocks, [], wanted, None, token)
    records = [
        r.__dict__
        for r in caplog.records
        if getattr(r, "read_event", "").startswith("recovery_check_")
    ]
    assert [r["read_event"] for r in records] == [
        "recovery_check_started",
        "recovery_check_interrupted",
    ]
    assert records[-1]["error_code"] == "JobCancelled"
