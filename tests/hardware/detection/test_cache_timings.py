"""The read times behind a cache result stay available for a later audit."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from support.detection import record_for
from support.scripted_drive import CachedBackend, DetectionBackend

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.cache import CacheDirection
from openaudiocopy.devices.hardware.detection import cache as cache_test
from openaudiocopy.devices.hardware.detection.cache import (
    MIN_SEEK_SECONDS,
    detect_cache,
)
from openaudiocopy.devices.hardware.detection.io import Samples
from openaudiocopy.devices.hardware.detection.model import (
    MAX_CACHE_TIMINGS,
    CacheDetection,
    CacheTiming,
    CacheTimingStage,
    DriveDetection,
    DriveRecord,
    Outcome,
    unknown,
)
from openaudiocopy.devices.hardware.detection.report import (
    detection_document,
    detection_summary,
)
from openaudiocopy.devices.hardware.detection.run import detect
from openaudiocopy.devices.hardware.detection.store import (
    MAX_BYTES,
    CapabilityStore,
    decode,
    encode,
)


def detected(backend: DetectionBackend) -> DriveDetection:
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)
    return detect(drive, token, clock=backend.clock)


def timing(**changes: object) -> CacheTiming:
    values: dict[str, Any] = {
        "stage": CacheTimingStage.CALIBRATION,
        "eviction_sectors": 16,
        "read_ahead_sectors": 0,
        "direction": CacheDirection.AFTER,
        "target": 4,
        "cold_seconds": (0.012, 0.013, 0.011),
        "warm_seconds": (0.0003, 0.0004, 0.0003),
        "after_reset_seconds": (),
        "threshold_seconds": 0.006,
        "passed": True,
    }
    values.update(changes)
    return CacheTiming(**values)


def test_passing_cache_test_records_every_comparison_behind_its_rule() -> None:
    result = detected(DetectionBackend())
    rule = result.cache.rule
    assert rule is not None and rule.eviction_sectors == 32
    timings = result.cache.timings

    # Target 4 has room only after it; 2048 and 3455 have room on both sides.
    trials = [
        (CacheDirection.AFTER, 4),
        (CacheDirection.BEFORE, 2048),
        (CacheDirection.AFTER, 2048),
        (CacheDirection.BEFORE, 3455),
        (CacheDirection.AFTER, 3455),
    ]
    assert [(item.stage, item.direction, item.target) for item in timings] == [
        (stage, direction, target)
        for stage in CacheTimingStage
        for direction, target in trials
    ]
    for item in timings:
        # The cold scan passed at half the extent that the later stages confirm.
        calibration = item.stage == CacheTimingStage.CALIBRATION
        assert item.eviction_sectors == (16 if calibration else 32)
        assert item.read_ahead_sectors == rule.read_ahead_sectors
        assert item.passed
        assert item.threshold_seconds == MIN_SEEK_SECONDS
        assert item.cold_seconds == pytest.approx((0.012,) * 3)
        assert item.warm_seconds == pytest.approx((0.0003,) * 3)
        resident = item.stage == CacheTimingStage.RESIDENT_WINDOW
        assert item.after_reset_seconds == pytest.approx(
            (0.012,) * 3 if resident else ()
        )
    assert result.cache.caching.observations == 9 * len(trials)


def test_rejected_candidates_keep_the_times_that_failed_them() -> None:
    result = detected(DetectionBackend(read_ahead=2))
    rule = result.cache.rule
    assert rule is not None and rule.read_ahead_sectors == 8

    rejected = [item for item in result.cache.timings if not item.passed]

    # Without a margin, read-ahead returns the target from cache after a
    # preceding window. The comparison stops at that first fast "cold" read.
    (failure,) = rejected
    assert failure.stage == CacheTimingStage.CALIBRATION
    assert (failure.eviction_sectors, failure.read_ahead_sectors) == (16, 0)
    assert (failure.direction, failure.target) == (CacheDirection.BEFORE, 2048)
    assert failure.cold_seconds == pytest.approx((0.0003,))
    assert failure.warm_seconds == pytest.approx((0.0003,))
    assert failure.cold_seconds[0] < failure.threshold_seconds == MIN_SEEK_SECONDS
    assert all(
        item.read_ahead_sectors == 8
        for item in result.cache.timings
        if item.stage != CacheTimingStage.CALIBRATION
    )


def test_inconclusive_cache_test_keeps_the_times_that_could_not_be_told_apart() -> None:
    backend = DetectionBackend()
    backend.slow_cache = True

    result = detected(backend)

    assert result.cache.caching.outcome == Outcome.INCONCLUSIVE
    assert result.cache.rule is None
    timings = result.cache.timings
    # One failed calibration for each extent and read-ahead margin tried.
    assert len(timings) == 5 * 4
    assert {item.eviction_sectors for item in timings} == {16, 64, 256, 1024, 1792}
    assert {item.read_ahead_sectors for item in timings} == {0, 8, 32, 128}
    for item in timings:
        assert item.stage == CacheTimingStage.CALIBRATION and not item.passed
        # Each read after clearing took longer than a seek, so every
        # calibration made its three comparisons before failing them.
        assert item.cold_seconds == pytest.approx((0.012,) * 3)
        assert item.warm_seconds == pytest.approx((0.012,) * 3)
        assert item.threshold_seconds == pytest.approx(3 * 0.012)


def test_cache_timings_are_saved_and_loaded_back_equal(tmp_path: Path) -> None:
    backend = DetectionBackend(read_ahead=2)
    record = DriveRecord(detected(backend))
    assert record.detection.cache.timings

    store = CapabilityStore(tmp_path)
    store.save(record)
    restored = store.load(backend.identity)

    assert restored == record
    assert restored is not None
    assert restored.detection.cache.timings == record.detection.cache.timings
    text = next(tmp_path.glob("*.cfg")).read_text()
    assert "[cache.timings]" in text


def test_saved_detection_without_cache_timings_needs_detection_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    section = "cache.timings"
    backend = CachedBackend()
    assert backend.identity is not None
    store = CapabilityStore(tmp_path)
    lines = encode(record_for(backend)).decode().splitlines(keepends=True)
    start = lines.index(f"[{section}]\n")
    data = "".join(lines[:start] + lines[start + 3 :]).encode()
    assert f"[{section}]".encode() not in data
    with pytest.raises(ValueError, match="sections"):
        decode(data)

    path = store.path(backend.identity)
    path.write_bytes(data)

    assert store.load(backend.identity) is None
    assert path.read_bytes() == data
    assert "Could not load saved drive tests" in caplog.text
    store.save(record_for(backend))
    assert store.load(backend.identity) == record_for(backend)


@pytest.mark.parametrize(
    "replacement",
    [
        b'data = "not a list"',
        b"data = [1]",
        b'data = [{"record": "builtins.dict", "fields": {}}]',
    ],
)
def test_malformed_saved_cache_timings_are_rejected(replacement: bytes) -> None:
    data = encode(record_for(CachedBackend()))
    assert data.count(b"data = []") == 1
    with pytest.raises(ValueError):
        decode(data.replace(b"data = []", replacement, 1))


def test_report_shows_cache_timings_as_evidence_not_in_the_summary() -> None:
    record = DriveRecord(detected(DetectionBackend()))
    first = record.detection.cache.timings[0]

    report = detection_document(record)

    measurements = report["measurements"]
    assert isinstance(measurements, dict)
    shown = measurements["cache"]["timings"]
    assert len(shown) == len(record.detection.cache.timings)
    assert shown[0] == {
        "stage": "calibration",
        "eviction_sectors": 16,
        "read_ahead_sectors": 0,
        "direction": "after",
        "target": 4,
        "cold_seconds": first.cold_seconds,
        "warm_seconds": first.warm_seconds,
        "after_reset_seconds": (),
        "threshold_seconds": MIN_SEEK_SECONDS,
        "passed": True,
    }
    summary = detection_summary(record.detection)
    assert report["summary"] == summary
    assert "seconds" not in str(summary) and "timings" not in str(summary)


def test_largest_permitted_cache_timing_sets_fit_the_saved_size_limit() -> None:
    record = record_for(CachedBackend())
    seconds = (0.012345678901234567,) * 3
    longest = timing(
        stage=CacheTimingStage.RESIDENT_WINDOW,
        eviction_sectors=8192,
        read_ahead_sectors=128,
        direction=CacheDirection.BEFORE,
        target=449999,
        cold_seconds=seconds,
        warm_seconds=seconds,
        after_reset_seconds=seconds,
        threshold_seconds=seconds[0],
    )
    cache = replace(record.detection.cache, timings=(longest,) * MAX_CACHE_TIMINGS)
    record = replace(record, detection=replace(record.detection, cache=cache))

    data = encode(record)

    assert len(data) <= MAX_BYTES
    assert decode(data) == record
    with pytest.raises(ValueError, match="timing records"):
        replace(cache, timings=(longest,) * (MAX_CACHE_TIMINGS + 1))


@pytest.mark.parametrize(
    "changes",
    [
        {"stage": "calibration"},
        {"direction": "after"},
        {"eviction_sectors": -1},
        {"target": 4.0},
        {"cold_seconds": (0.01,) * 4},
        {"warm_seconds": [0.0003]},
        {"after_reset_seconds": (float("nan"),)},
        {"cold_seconds": (-0.01,)},
        {"threshold_seconds": float("inf")},
        {"passed": 1},
    ],
)
def test_invalid_cache_timing_cannot_be_recorded(changes: dict[str, Any]) -> None:
    assert timing().passed
    with pytest.raises(ValueError):
        timing(**changes)


def test_cache_detection_accepts_only_timing_records() -> None:
    not_timings: dict[str, Any] = {"timings": ["not a timing"]}
    with pytest.raises(ValueError, match="timing records"):
        replace(CacheDetection(unknown()), **not_timings)


def test_missing_displacement_geometry_is_not_reported_as_ambiguous_timing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cache_test, "_trials", lambda *_args: ())
    backend = DetectionBackend()
    token = CancellationToken()
    drive = HardwareService(backend).load(backend.info.identifier, token)

    with drive.inspect(token, clock=backend.clock) as session:
        samples = Samples(
            session, token, drive.info.max_read_sectors, clock=backend.clock
        )
        result = detect_cache(samples)

    assert result.caching.outcome == Outcome.INCONCLUSIVE
    assert result.rule is None and result.timings == ()
    assert "No cache-clearing window fits" in result.caching.reason
    assert "timings" not in result.caching.reason
