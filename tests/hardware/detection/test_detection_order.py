"""Basic C2 checks precede optional exploration of additional speeds."""

from dataclasses import replace

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import CacheRule
from openaudiocopy.devices.hardware.detection import run
from openaudiocopy.devices.hardware.detection.io import InconclusiveDetection, Samples
from openaudiocopy.devices.hardware.detection.model import (
    CacheDetection,
    Finding,
    Outcome,
)
from openaudiocopy.devices.hardware.detection.speeds import DetectionSpeeds

from .test_speeds import RateBackend


@pytest.mark.parametrize("exhaust", ["time", "commands", "sectors"])
@pytest.mark.parametrize(
    "fault,expected", [("reliable", Outcome.YES), ("missed", Outcome.NO)]
)
def test_optional_speed_limits_preserve_completed_c2_comparisons(
    monkeypatch: pytest.MonkeyPatch, exhaust: str, fault: str, expected: Outcome
) -> None:
    backend = RateBackend()
    backend.c2_fault = fault
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    original = run.validate_cache_speeds
    compare = run.detect_reliability
    compared = False

    def compare_c2(
        samples: Samples, plain: CacheRule | None, c2: CacheRule | None
    ) -> Finding:
        nonlocal compared
        result = compare(samples, plain, c2)
        compared = True
        return result

    stages = []

    def consume_stage(
        samples: Samples,
        control: DriveControl,
        speeds: DetectionSpeeds,
        baseline: CacheDetection,
        *,
        c2: bool = False,
    ) -> CacheDetection:
        assert compared
        result = original(samples, control, speeds, baseline, c2=c2)
        assert result.rule is not None
        # A completed baseline can be followed by expensive optional rate
        # exploration. Reproduce exhaustion without changing its measured rule.
        if exhaust == "time":
            backend.elapsed = samples.stage_deadline
        elif exhaust == "commands":
            samples.commands = 12000
        else:
            samples.sectors = 500000
        with pytest.raises(InconclusiveDetection):
            samples.check_budget(1)
        stages.append((c2, backend.elapsed, samples.commands, samples.sectors))
        return replace(
            result,
            caching=replace(
                result.caching,
                reason="Baseline passed; further rate tests exhausted their budget",
            ),
        )

    monkeypatch.setattr(run, "detect_reliability", compare_c2)
    monkeypatch.setattr(run, "validate_cache_speeds", consume_stage)
    result = run.detect(drive, token, clock=backend.clock)

    assert [stage[0] for stage in stages] == [False, True]
    assert result.c2_reliable.outcome == expected
    assert result.c2_reliable.observations > 0
    assert backend.elapsed <= 600
    assert all(connection.closed for connection in backend.connections)
