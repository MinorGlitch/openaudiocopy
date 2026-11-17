"""Saved paired-corruption failures from audit seed 2026103013."""

import json
from pathlib import Path

import pytest

from openaudiocopy.core.models.recovery import RecoveryQuality

from . import policy_benchmark as benchmark

CASES = json.loads(Path(__file__).with_name("paired_errors.json").read_text())


@pytest.mark.parametrize("saved", CASES, ids=[item["case"]["name"] for item in CASES])
@pytest.mark.parametrize("mode", ["adaptive", "fixed", "diagnostics", "disabled"])
def test_paired_errors_expose_limits_of_two_read_agreement(
    saved: dict, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    values = dict(saved["case"])
    values["quality"] = RecoveryQuality(values["quality"])
    values["bad_sectors"] = tuple(values["bad_sectors"])
    case = benchmark.Case(**values)
    monkeypatch.setattr(benchmark, "INITIAL_RATE", saved["initial"])

    diagnostics = None
    if mode in ("diagnostics", "disabled"):
        diagnostics = mode == "diagnostics"
    policy = "fixed" if mode == "fixed" else "adaptive"
    result = benchmark.run_case(case, policy, diagnostics_only=diagnostics)

    assert result.maximum_attempts <= case.quality.attempts
    assert not result.exact_delivered_pcm
    assert result.complete
    assert result.missing_frames == result.unresolved_frames == 0
    if diagnostics is not None:
        assert result.set_commands == 2
        assert result.recovery_rates == ()
