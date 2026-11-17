"""A user's forced setting must never become a measured capability."""

from dataclasses import replace

import pytest

from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.detection.model import (
    CacheChoice,
    CacheDetection,
    Choice,
    DriveOptions,
    Finding,
    Outcome,
    unknown,
)
from openaudiocopy.devices.hardware.detection.report import (
    detection_document,
    detection_summary,
)

from ..cache_fakes import CachedBackend
from .test_store_strategy import record_for


def test_forced_features_do_not_change_reported_measurements() -> None:
    record = record_for(CachedBackend())
    record = replace(
        record,
        detection=replace(
            record.detection,
            cache=CacheDetection(unknown()),
            c2_cache=CacheDetection(unknown()),
        ),
        options=DriveOptions(cache=CacheChoice.UNCACHED, c2=Choice.ON),
    )
    report = detection_document(record)
    assert record.detection.identity is not None
    assert report["summary"] == {
        "drive": record.detection.identity.model,
        "cache_clearing": "unproven",
        "sample_positioning": "consistent",
        "c2_support": "yes",
        "c2_auto_use": "disabled",
        "c2_reason": "C2 cache clearing was not established",
    }
    settings, measurements = report["settings"], report["measurements"]
    assert isinstance(settings, dict) and isinstance(measurements, dict)
    assert settings["c2"] == "on"
    assert measurements["c2_support"]["observations"] == 3


@pytest.mark.parametrize(
    ("support", "reliability", "cache", "expected"),
    [
        (Outcome.NO, Outcome.INCONCLUSIVE, True, "disabled"),
        (Outcome.YES, Outcome.NO, True, "disabled"),
        (Outcome.YES, Outcome.INCONCLUSIVE, True, "enabled"),
        (Outcome.YES, Outcome.YES, False, "disabled"),
        (Outcome.YES, Outcome.YES, True, "enabled"),
    ],
)
def test_c2_auto_use_separates_capability_from_error_reporting(
    support: Outcome, reliability: Outcome, cache: bool, expected: str
) -> None:
    result = record_for(CachedBackend()).detection
    result = replace(
        result,
        c2_support=Finding(support, "Command test", 3),
        c2_reliable=Finding(reliability, "Error comparison", 10),
        c2_cache=result.c2_cache if cache else CacheDetection(unknown()),
    )
    summary = detection_summary(result)
    assert summary["c2_support"] == support.value
    assert summary["c2_auto_use"] == expected


def test_uncached_measurement_does_not_claim_cache_displacement() -> None:
    result = record_for(CachedBackend()).detection
    result = replace(
        result,
        cache=CacheDetection(
            Finding(Outcome.NO, "No cache measured", 20),
            CacheRule(CacheMethod.UNCACHED),
        ),
    )
    assert detection_summary(result)["cache_clearing"] == "not_required"
