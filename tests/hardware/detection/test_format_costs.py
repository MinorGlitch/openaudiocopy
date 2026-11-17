"""Compare actual acquisition costs without changing read evidence requirements."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.models.drive_speed import (
    ControlStatus,
    SpeedChange,
    SpeedReason,
)
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.detection.io import (
    InconclusiveDetection,
    Observation,
    Samples,
)
from openaudiocopy.devices.hardware.detection.model import (
    CacheChoice,
    CacheDetection,
    Choice,
    DriveOptions,
    DriveRecord,
    ReadFormatTimings,
)
from openaudiocopy.devices.hardware.detection.report import detection_summary
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.devices.hardware.detection.strategy import select_strategy
from openaudiocopy.devices.hardware.detection.timing import (
    compare_read_formats,
    measure_read_formats,
)

from ..cache_fakes import CachedBackend
from .fakes import DetectionBackend
from .test_store_strategy import record_for


def rules() -> tuple[CacheRule, CacheRule]:
    def rule(sectors: int) -> CacheRule:
        return CacheRule(
            method=CacheMethod.DISPLACE,
            eviction_sectors=SectorCount(sectors),
            max_read_sectors=SectorCount(64),
            tested_speeds=(None, 1765),
        )

    return rule(32), rule(512)


@pytest.fixture
def acquisition() -> Iterator[tuple[Samples, DetectionBackend]]:
    backend = DetectionBackend()
    backend.info = replace(backend.info, max_read_sectors=SectorCount(64))
    backend.command_seconds = 0.1
    backend.inner_seek_seconds = backend.outer_seek_seconds = 0.0
    backend.slow_cache = True
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with drive.inspect(token, clock=backend.clock) as session:
        yield Samples(session, token, SectorCount(64), clock=backend.clock), backend


def fast_pcm() -> ReadFormatTimings:
    return ReadFormatTimings(
        pcm_single=(1.0, 1.1, 1.2),
        c2_single=(2.0, 2.1, 2.2),
        pcm_grouped=(8.0, 9.0, 10.0),
        c2_grouped=(12.0, 13.0, 14.0),
        packet_sectors=64,
        group_packets=8,
        speed=None,
    )


def measured_record(timings: ReadFormatTimings | None) -> DriveRecord:
    record = record_for(CachedBackend())
    pcm_rule, c2_rule = rules()
    return replace(
        record,
        detection=replace(
            record.detection,
            cache=CacheDetection(record.detection.cache.caching, pcm_rule),
            c2_cache=CacheDetection(record.detection.c2_cache.caching, c2_rule),
            read_timings=timings,
        ),
    )


@pytest.mark.parametrize("maximum", [8, 16, 32, 64])
def test_cost_includes_eviction_confirmation_and_shared_group_clearing(
    acquisition: tuple[Samples, DetectionBackend],
    maximum: int,
) -> None:
    samples, _ = acquisition
    samples.maximum = SectorCount(maximum)
    result = measure_read_formats(samples, *rules(), speed=None)

    # Eviction retains its full bound when commands are smaller. Groups share
    # each clearing across 8 targets; PCM still needs two complete acquisitions.
    pcm_clear = (32 + maximum - 1) // maximum
    c2_clear = (512 + maximum - 1) // maximum
    assert result.pcm_single == pytest.approx((0.2 * (pcm_clear + 1),) * 3)
    assert result.c2_single == pytest.approx((0.1 * (c2_clear + 1),) * 3)
    assert result.pcm_grouped == pytest.approx((0.2 * (pcm_clear + 8),) * 3)
    assert result.c2_grouped == pytest.approx((0.1 * (c2_clear + 8),) * 3)
    assert result.packet_sectors == maximum and result.group_packets == 8
    assert result.pcm_faster == (maximum < 64)
    assert select_strategy(measured_record(result)).secure.use_c2 == (maximum == 64)


def test_initial_seek_and_spinup_are_not_charged_to_first_format(
    acquisition: tuple[Samples, DetectionBackend],
) -> None:
    samples, backend = acquisition

    def cold_start() -> None:
        if len(backend.log) == 1:
            backend.elapsed += 10.0

    backend.after_read = cold_start
    result = measure_read_formats(samples, *rules(), speed=None)

    assert backend.elapsed > 20.0
    assert result.pcm_single == pytest.approx((0.4,) * 3)
    assert result.c2_single == pytest.approx((0.9,) * 3)


@pytest.mark.parametrize(
    "fault", ["flagged", "missing_flags", "format_pcm", "pcm_pair"]
)
def test_unusable_audio_cannot_establish_a_faster_format(
    acquisition: tuple[Samples, DetectionBackend],
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    samples, _ = acquisition
    original_read = samples.read
    pcm_reads = 0

    def faulty_read(start: int, count: int = 1, *, c2: bool = False) -> Observation:
        nonlocal pcm_reads
        observed = original_read(start, count, c2=c2)
        if count != 3:
            return observed
        if c2 and fault == "flagged":
            assert observed.flags is not None
            return replace(observed, flags=b"\x01" + observed.flags[1:])
        if c2 and fault == "missing_flags":
            return replace(observed, flags=None)
        if not c2:
            pcm_reads += 1
        if (c2 and fault == "format_pcm") or (
            not c2 and fault == "pcm_pair" and pcm_reads % 2 == 0
        ):
            return replace(
                observed,
                pcm=bytes([observed.pcm[0] ^ 1]) + observed.pcm[1:],
            )
        return observed

    monkeypatch.setattr(samples, "read", faulty_read)
    with pytest.raises(InconclusiveDetection, match="audio|Audio|C2"):
        measure_read_formats(samples, *rules(), speed=None)


def test_cancellation_during_cost_comparison_is_not_an_inconclusive_result(
    acquisition: tuple[Samples, DetectionBackend],
) -> None:
    samples, backend = acquisition

    def cancel_read() -> None:
        if len(backend.log) == 4:
            samples.cancel.cancel()

    backend.after_read = cancel_read
    with pytest.raises(JobCancelled):
        measure_read_formats(samples, *rules(), speed=None)
    assert len(backend.log) == 4


@pytest.mark.parametrize("choice", list(Choice))
def test_explicit_format_choice_overrides_cost_measurement(choice: Choice) -> None:
    record = replace(measured_record(fast_pcm()), options=DriveOptions(c2=choice))
    strategy = select_strategy(record)

    assert strategy.secure.use_c2 == (choice == Choice.ON)
    expected_rule = (
        record.detection.c2_cache.rule
        if choice == Choice.ON
        else record.detection.cache.rule
    )
    assert strategy.cache_rule == expected_rule


@pytest.mark.parametrize("field", ["pcm_single", "pcm_grouped"])
@pytest.mark.parametrize("position", range(3))
@pytest.mark.parametrize("losing_margin", [0.0, 0.1])
def test_auto_needs_a_win_at_every_position_in_both_geometries(
    field: str, position: int, losing_margin: float
) -> None:
    baseline = fast_pcm()
    values = list(getattr(baseline, field))
    competitor = getattr(baseline, field.replace("pcm", "c2"))
    values[position] = competitor[position] + losing_margin
    if field == "pcm_single":
        timings = replace(baseline, pcm_single=tuple(values))
    else:
        timings = replace(baseline, pcm_grouped=tuple(values))

    assert not timings.pcm_faster
    assert select_strategy(measured_record(timings)).secure.use_c2


@pytest.mark.parametrize("cache", [CacheChoice.UNCACHED, CacheChoice.DISPLACE])
def test_costs_of_detected_cache_rule_do_not_override_an_explicit_assumption(
    cache: CacheChoice,
) -> None:
    record = replace(measured_record(fast_pcm()), options=DriveOptions(cache=cache))
    assert select_strategy(record).secure.use_c2


def test_missing_timings_preserve_supported_c2_auto_selection() -> None:
    assert select_strategy(measured_record(None)).secure.use_c2


def test_saved_timings_preserve_capability_and_explain_cost_selection(
    tmp_path: Path,
) -> None:
    record = measured_record(fast_pcm())
    identity = record.detection.identity
    assert identity is not None
    store = CapabilityStore(tmp_path)
    store.save(record)
    restored = store.load(identity)

    assert restored == record
    assert restored is not None
    assert not select_strategy(restored).secure.use_c2
    summary = detection_summary(restored.detection)
    assert summary["c2_support"] == "yes"
    assert summary["c2_auto_use"] == "disabled"
    assert "PCM measured faster" in str(summary["c2_reason"])
    assert restored.detection.c2_reliable == record.detection.c2_reliable


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf"), True])
def test_invalid_time_cannot_select_a_format(bad: float) -> None:
    with pytest.raises(ValueError):
        replace(fast_pcm(), pcm_single=(1.0, bad, 1.0))


def test_saved_timing_speed_must_be_validated_for_both_formats() -> None:
    record = measured_record(fast_pcm())
    with pytest.raises(ValueError, match="validated speed"):
        replace(record.detection, read_timings=replace(fast_pcm(), speed=2823))


def test_comparison_uses_a_speed_validated_for_both_formats(
    acquisition: tuple[Samples, DetectionBackend],
) -> None:
    samples, _ = acquisition
    pcm_rule, c2_rule = rules()
    pcm_rule = replace(pcm_rule, tested_speeds=(1765, 2823, 4234))
    c2_rule = replace(c2_rule, tested_speeds=(1765, 2823))
    control = Mock(spec=DriveControl)
    control.set_speed.return_value = SpeedChange(
        reason=SpeedReason.DISCOVERY,
        requested_kbps=2823,
        reported_kbps=2823,
        status=ControlStatus.CONFIRMED,
    )

    result = compare_read_formats(samples, control, pcm_rule, c2_rule)

    assert result.speed == 2823
    control.set_speed.assert_called_once_with(
        2823, SpeedReason.DISCOVERY, samples.cancel
    )


@pytest.mark.parametrize("failure", ["no_shared_speed", "unavailable", "rounded"])
def test_comparison_does_not_read_at_an_unvalidated_speed(
    acquisition: tuple[Samples, DetectionBackend], failure: str
) -> None:
    samples, backend = acquisition
    pcm_rule, c2_rule = rules()
    pcm_rule = replace(pcm_rule, tested_speeds=(1765,))
    c2_rule = replace(
        c2_rule,
        tested_speeds=(2823,) if failure == "no_shared_speed" else (1765,),
    )
    control = Mock(spec=DriveControl)
    control.set_speed.return_value = SpeedChange(
        reason=SpeedReason.DISCOVERY,
        requested_kbps=1765,
        reported_kbps=2823,
        status=ControlStatus.UNAVAILABLE
        if failure == "unavailable"
        else ControlStatus.ROUNDED,
    )

    with pytest.raises(InconclusiveDetection, match="speed"):
        compare_read_formats(samples, control, pcm_rule, c2_rule)
    assert not backend.log
    if failure == "no_shared_speed":
        control.set_speed.assert_not_called()
