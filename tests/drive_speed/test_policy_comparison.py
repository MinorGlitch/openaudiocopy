"""Integrity and measurement checks of the shared-reader policy experiment."""

import wave
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.speed_policy import RecoverySpeedPolicy
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.drive_speed import SpeedRequest, SpeedSettings
from openaudiocopy.core.models.recovery import ReadObservation, RecoveryQuality
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.hardware.interfaces import AudioTransfer

from . import policy_benchmark
from .helpers import SpeedBackend, SpeedConnection
from .policy_benchmark import (
    CASES,
    INITIAL_RATE,
    NOMINAL_RATES,
    Case,
    EacInspiredPolicy,
    FixedPolicy,
    Timing,
    run_case,
)
from .test_pipeline import job


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.name)
def test_policy_comparison_preserves_audio_and_retry_budget(case: Case) -> None:
    results = [run_case(case, name) for name in ("fixed", "eac_inspired", "adaptive")]
    for result in results:
        assert result.exact_delivered_pcm
        assert result.delivered_frames + result.missing_frames == result.total_frames
        assert result.maximum_attempts <= case.quality.attempts
        assert result.query_commands == result.set_commands + 1
        if result.complete:
            assert result.missing_frames == result.unresolved_frames == 0
            assert result.failure is None
        else:
            assert result.missing_frames >= result.unresolved_frames > 0
            assert result.failure == "unresolved_audio"

    # The authored nonfresh source never becomes independent because speed changes.
    if case.fault == "cached":
        assert all(not row.complete and row.nonfresh_reads > 0 for row in results)
    else:
        assert results[-1].complete


def test_simulated_time_charges_every_speed_set_and_readback() -> None:
    case = next(case for case in CASES if case.name == "short_rate_read_errors")
    baseline = run_case(case, "adaptive")
    extra = run_case(
        case, "adaptive", timing=Timing(set_seconds=0.170, query_seconds=0.062)
    )
    assert baseline.complete and extra.complete
    assert baseline.rate_trace == extra.rate_trace
    assert baseline.read_commands == extra.read_commands
    expected = baseline.set_commands * 0.100 + baseline.query_commands * 0.050
    assert extra.simulated_seconds - baseline.simulated_seconds == pytest.approx(
        expected
    )


def test_cached_observation_abort_reports_unread_remainder() -> None:
    case = next(case for case in CASES if case.fault == "cached")
    row = run_case(case, "adaptive")
    assert not row.complete
    assert row.unresolved_frames < row.missing_frames
    assert row.delivered_frames > 0


def test_diagnostic_overhead_pair_has_identical_io_and_output() -> None:
    case = replace(CASES[0], sectors=64)
    without = run_case(case, "adaptive", diagnostics_only=False)
    with_diagnostics = run_case(case, "adaptive", diagnostics_only=True)
    assert without.complete and with_diagnostics.complete
    assert without.exact_delivered_pcm and with_diagnostics.exact_delivered_pcm
    assert without.read_commands == with_diagnostics.read_commands
    assert without.simulated_seconds == with_diagnostics.simulated_seconds
    assert without.set_commands == with_diagnostics.set_commands == 2


def test_ignored_commands_are_actually_attempted_without_becoming_real_rates() -> None:
    case = next(case for case in CASES if case.ignored)
    for name in ("fixed", "eac_inspired", "adaptive"):
        row = run_case(case, name)
        assert row.complete and 3 <= row.set_commands <= 20
        assert any(
            request is not None and request < actual
            for request, actual in row.rate_trace
        )
        assert all(actual == INITIAL_RATE for _, actual in row.rate_trace)
        if name == "adaptive":
            assert row.recovery_rates == ()


def observation(
    position: int, attempt: int, *, accepted: bool = False
) -> ReadObservation:
    return ReadObservation(
        source=SampleRange(
            SampleFramePosition(position), SampleFramePosition(position + 588)
        ),
        attempt=attempt,
        limit=64,
        elapsed_seconds=0.1 * attempt,
        independent_reads=attempt,
        placed_reads=attempt,
        minimum_support=1,
        maximum_deficit=5,
        unresolved_frames=0 if accepted else 1,
        read_errors=0,
        alignment_failures=0,
        c2_marked_frames=0,
        recovering=not accepted,
        accepted=accepted,
        new_problem=not accepted,
    )


def test_eac_reference_ceiling_counter_survives_successful_reading() -> None:
    policy = EacInspiredPolicy(INITIAL_RATE, NOMINAL_RATES, 10_000_000)
    top = policy.ceiling
    position = 0
    for episode in range(1, 10):
        request = policy.observe(observation(position, 2))
        assert request is not None
        policy.applied(request, request.expected_kbps)
        if episode < 9:
            assert policy.ceiling == top and policy.trouble == episode
            next_position = policy.next_ramp
            request = policy.observe(observation(next_position - 588, 2, accepted=True))
            assert request is not None and request.expected_kbps == INITIAL_RATE
            policy.applied(request, request.expected_kbps)
            position = next_position + 588
    assert policy.ceiling == top - 1
    assert policy.current == policy.ceiling
    assert policy.trouble == 0
    assert policy.interval == 170 * 588


def test_eac_retry_decrease_keeps_original_acceleration_deadline() -> None:
    policy = EacInspiredPolicy(INITIAL_RATE, NOMINAL_RATES, 1_000_000)
    request = policy.observe(observation(0, 2))
    assert request is not None
    policy.applied(request, request.expected_kbps)
    prior = policy.interval, policy.next_ramp, policy.trouble
    request = policy.observe(observation(0, 16))
    assert request is not None
    policy.applied(request, request.expected_kbps)
    assert (policy.interval, policy.next_ramp, policy.trouble) == prior
    assert policy.observe(observation(0, 32)) is None


def test_fixed_reference_keeps_problems_between_checkpoints() -> None:
    policy = FixedPolicy(INITIAL_RATE)
    first = policy.observe(observation(0, 2))
    assert first is not None
    policy.applied(first, first.expected_kbps)
    assert policy.observe(observation(0, 3)) is None
    second = policy.observe(replace(observation(0, 4), new_problem=False))
    assert second is not None and second.expected_kbps == first.expected_kbps // 2


class OldProvisionalGate(RecoverySpeedPolicy):
    def observe(self, value: ReadObservation) -> SpeedRequest | None:
        return super().observe(
            replace(
                value,
                rejected_rounds=0,
                ordering_unresolved=False,
                recent_matching_reads=0,
            )
        )


def test_ordering_rejection_overrules_provisional_zero_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = next(case for case in CASES if case.fault == "omission")
    fixed = run_case(case, "fixed")
    current = run_case(case, "adaptive")
    assert fixed.complete and fixed.maximum_attempts == 32
    assert current.complete and current.exact_delivered_pcm
    assert current.maximum_attempts == 16

    monkeypatch.setattr(policy_benchmark, "RecoverySpeedPolicy", OldProvisionalGate)
    previous = run_case(case, "adaptive")
    assert not previous.complete and previous.maximum_attempts == 64
    assert previous.missing_frames == previous.total_frames


class OmissionConnection(SpeedConnection):
    def __init__(self, backend: SpeedBackend) -> None:
        super().__init__(backend)
        self.leading_reads = 0

    def read_audio(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool,
        c2: bool,
    ) -> AudioTransfer:
        transfer = super().read_audio(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        if start != 0:
            return transfer
        self.leading_reads += 1
        if self.leading_reads == 1 or self.source.rate <= 8 * 176:
            return transfer

        pcm = self.source.raw[2 : count * 2352 + 2]
        if c2:
            pcm = b"".join(
                pcm[index : index + 2352] + bytes(294)
                for index in range(0, len(pcm), 2352)
            )
        return AudioTransfer(pcm, c2_pointers=c2, fresh=True)


class OmissionBackend(SpeedBackend):
    def __init__(self) -> None:
        super().__init__()
        self.raw = b"\x34\x76" + b"\x01\x02\x03\x04" * 64 + self.raw[258:]

    def connect(self, identifier: str, cancel: CancellationToken) -> OmissionConnection:
        connection = OmissionConnection(self)
        self.connections.append(connection)
        return connection


def test_ordering_recovery_reaches_the_extraction_job(tmp_path: Path) -> None:
    backend = OmissionBackend()
    result = job(
        backend,
        tmp_path,
        SpeedSettings(reduce_speed=True),
        quality=RecoveryQuality.HIGH,
        use_c2=False,
    ).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    test, copy = result.tracks[0].passes
    assert test.recovery.attempts == copy.recovery.attempts + 14
    assert all(
        p.recovery.read_errors == p.recovery.c2_marked_frames == 0 for p in (test, copy)
    )
    rendered = b""
    for track in result.tracks:
        with wave.open(str(track.output), "rb") as audio:
            rendered += audio.readframes(audio.getnframes())
    assert rendered == backend.raw
    assert backend.rate == INITIAL_RATE
