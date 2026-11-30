"""A forced setting or an assumption must never become a measured capability."""

from dataclasses import replace

import pytest

from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.detection.model import (
    CacheChoice,
    CacheDetection,
    DriveOptions,
    DriveRecord,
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
        ),
        options=DriveOptions(cache=CacheChoice.UNCACHED, use_c2=True),
    )
    report = detection_document(record)
    assert record.detection.identity is not None
    # The summary describes automatic settings, whatever the user forced.
    assert report["summary"] == {
        "drive": record.detection.identity.model,
        "cache_clearing": "assumed",
        "sample_positioning": "consistent",
        "c2_support": "yes",
    }
    settings, measurements = report["settings"], report["measurements"]
    assert isinstance(settings, dict) and isinstance(measurements, dict)
    assert settings["use_c2"] is True
    assert measurements["c2_support"]["observations"] == 3
    assert measurements["cache"]["rule"] is None
    strategy = report["strategy"]
    assert isinstance(strategy, dict)
    assert strategy["cache_rule_origin"] == "user_choice"
    assert strategy["cache_rule"]["method"] == CacheMethod.UNCACHED
    assert strategy["use_c2"] is True
    assert "Assumption: this read path does not cache audio" in strategy["notes"]


@pytest.mark.parametrize("support", list(Outcome))
@pytest.mark.parametrize("chosen", [False, True])
def test_report_keeps_what_the_drive_returns_apart_from_the_users_c2_choice(
    support: Outcome, chosen: bool
) -> None:
    record = record_for(CachedBackend())
    record = replace(
        record,
        detection=replace(
            record.detection, c2_support=Finding(support, "Command test", 3)
        ),
        options=DriveOptions(use_c2=chosen),
    )

    report = detection_document(record)

    summary, strategy = report["summary"], report["strategy"]
    assert isinstance(summary, dict) and isinstance(strategy, dict)
    assert summary["c2_support"] == support.value
    assert strategy["use_c2"] is (chosen and support == Outcome.YES)


def test_assumed_cache_rule_is_labelled_and_kept_out_of_the_measurements() -> None:
    record = record_for(CachedBackend())
    inconclusive = CacheDetection(unknown("Read timings did not distinguish"))
    record = replace(
        record,
        detection=replace(record.detection, cache=inconclusive),
    )

    report = detection_document(record)

    summary, strategy = report["summary"], report["strategy"]
    measurements = report["measurements"]
    assert isinstance(summary, dict) and isinstance(strategy, dict)
    assert isinstance(measurements, dict)
    assert summary["cache_clearing"] == "assumed"
    assert strategy["cache_rule_origin"] == "assumed"
    assert strategy["cache_rule"]["method"] == CacheMethod.DISPLACE
    assert strategy["cache_rule"]["eviction_sectors"] == 512
    assert strategy["cache_rule"]["read_ahead_sectors"] == 0
    assert (
        "Cache behavior could not be measured; assuming the drive caches "
        "and clearing with 512 sectors"
    ) in strategy["notes"]
    assert measurements["cache"]["rule"] is None
    assert measurements["cache"]["caching"]["outcome"] == Outcome.INCONCLUSIVE


def test_observed_caching_without_a_rule_stays_unproven() -> None:
    result = record_for(CachedBackend()).detection
    uncleared = CacheDetection(Finding(Outcome.YES, "No tested method worked", 18))
    result = replace(result, cache=uncleared)

    report = detection_document(DriveRecord(result))

    summary, strategy = report["summary"], report["strategy"]
    assert isinstance(summary, dict) and isinstance(strategy, dict)
    assert summary["cache_clearing"] == "unproven"
    assert strategy["cache_rule"] is None
    assert strategy["cache_rule_origin"] is None


def test_report_shows_the_floored_rule_beside_the_measured_one() -> None:
    record = record_for(CachedBackend())
    assert record.detection.cache.rule is not None
    assert record.detection.cache.rule.eviction_sectors == SectorCount(16)

    report = detection_document(record)

    summary, strategy = report["summary"], report["strategy"]
    measurements = report["measurements"]
    assert isinstance(summary, dict) and isinstance(strategy, dict)
    assert isinstance(measurements, dict)
    assert summary["cache_clearing"] == "verified"
    assert measurements["cache"]["rule"]["eviction_sectors"] == 16
    assert strategy["cache_rule_origin"] == "measured"
    assert strategy["cache_rule"]["eviction_sectors"] == 512
    assert (
        "Measured cache clearing of 16 sectors "
        "raised to the 512-sector minimum for reading"
    ) in strategy["notes"]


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
