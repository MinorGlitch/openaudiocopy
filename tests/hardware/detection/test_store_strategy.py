from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.detection.model import (
    CacheChoice,
    CacheDetection,
    Choice,
    DriveDetection,
    DriveOptions,
    DriveRecord,
    Finding,
    Outcome,
    unknown,
)
from openaudiocopy.devices.hardware.detection.store import (
    CapabilityStore,
    decode,
    encode,
)
from openaudiocopy.devices.hardware.detection.strategy import configure, select_strategy

from ..cache_fakes import CachedBackend


def record_for(backend: CachedBackend) -> DriveRecord:
    cache = CacheDetection(
        Finding(Outcome.YES, "Fixture cache", 9),
        CacheRule(CacheMethod.DISPLACE, SectorCount(16), tested_speeds=()),
    )
    return DriveRecord(
        DriveDetection(
            backend.identity,
            "2026-10-27T00:00:00+00:00",
            "a" * 64,
            cache,
            Finding(Outcome.YES, "Fixture overlap", 18),
            Finding(Outcome.YES, "Fixture C2 payload", 3),
            unknown("Clean disc"),
            cache,
        )
    )


def test_native_cfg_roundtrip_keeps_facts_and_assumptions_separate(
    tmp_path: Path,
) -> None:
    backend = CachedBackend()
    record = replace(
        record_for(backend),
        options=DriveOptions(
            cache=CacheChoice.UNCACHED, accurate_stream=Choice.OFF, c2=Choice.ON
        ),
    )
    store = CapabilityStore(tmp_path)
    store.save(record)
    assert store.load(backend.identity) == record
    assert decode(encode(record)) == record
    text = next(tmp_path.glob("*.cfg")).read_text()
    assert "[cache]" in text and "[settings]" in text and "cache = uncached" in text
    strategy = select_strategy(record)
    assert (
        strategy.cache_rule is not None
        and strategy.cache_rule.method == CacheMethod.UNCACHED
    )
    assert strategy.secure.align_reads and strategy.secure.use_c2
    assert len(strategy.notes) == 4
    assert record.detection.cache.caching.outcome == Outcome.YES


@pytest.mark.parametrize("choice", list(Choice))
@pytest.mark.parametrize(
    ("support", "reliability"),
    [
        (Outcome.YES, Outcome.YES),
        (Outcome.YES, Outcome.NO),
        (Outcome.YES, Outcome.INCONCLUSIVE),
        (Outcome.NO, Outcome.INCONCLUSIVE),
        (Outcome.INCONCLUSIVE, Outcome.INCONCLUSIVE),
    ],
)
def test_c2_choices_require_support_but_not_a_positive_error_experiment(
    choice: Choice, support: Outcome, reliability: Outcome
) -> None:
    record = record_for(CachedBackend())
    record = replace(
        record,
        detection=replace(
            record.detection,
            c2_support=Finding(support, "Command test"),
            c2_reliable=Finding(reliability, "Error comparison"),
        ),
        options=DriveOptions(c2=choice),
    )

    enabled = support == Outcome.YES and (
        choice == Choice.ON or choice == Choice.AUTO and reliability != Outcome.NO
    )
    assert select_strategy(record).secure.use_c2 == enabled


def test_declared_features_only_fill_inconclusive_auto_settings() -> None:
    backend = CachedBackend()
    source = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    declared = SecureSettings(align_reads=False, bypass_cache=True, use_c2=True)
    source = source.with_declared_features(declared)
    record = record_for(backend)
    record = replace(
        record,
        detection=replace(
            record.detection,
            cache=CacheDetection(unknown()),
            accurate_stream=unknown(),
            c2_support=unknown(),
            c2_reliable=unknown(),
            c2_cache=CacheDetection(unknown()),
        ),
    )

    assert configure(source, record).secure_settings == declared
    assert record.detection.accurate_stream.outcome == Outcome.INCONCLUSIVE

    explicit = replace(
        record,
        options=DriveOptions(
            cache=CacheChoice.UNCACHED, accurate_stream=Choice.OFF, c2=Choice.OFF
        ),
    )
    changed = configure(source, explicit)
    assert changed.secure_settings == SecureSettings(
        align_reads=True, bypass_cache=False, use_c2=False
    )
    # Changing choices back to Auto retains the adapter's original guarantees.
    assert configure(changed, record).secure_settings == declared

    conclusive = replace(
        record,
        detection=replace(
            record.detection,
            cache=CacheDetection(
                Finding(Outcome.NO, "Uncached fixture"), CacheRule(CacheMethod.UNCACHED)
            ),
            accurate_stream=Finding(Outcome.NO, "Observed shifted reads"),
            c2_support=Finding(Outcome.NO, "C2 command rejected"),
        ),
    )
    assert configure(source, conclusive).secure_settings == changed.secure_settings


@pytest.mark.parametrize(
    "field", ["device_id", "model", "firmware", "transport", "environment"]
)
def test_saved_results_never_follow_a_different_identity(
    tmp_path: Path, field: str
) -> None:
    backend = CachedBackend()
    assert backend.identity is not None
    store = CapabilityStore(tmp_path)
    store.save(record_for(backend))
    assert store.load(replace(backend.identity, **{field: "changed"})) is None


def test_failed_atomic_save_preserves_previous_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = CachedBackend()
    record = record_for(backend)
    store = CapabilityStore(tmp_path)
    store.save(record)

    def fail(_source: str, _destination: Path) -> None:
        raise OSError("Fixture replacement failure")

    monkeypatch.setattr(
        "openaudiocopy.devices.hardware.detection.store.os.replace", fail
    )
    with pytest.raises(OSError):
        store.save(replace(record, options=DriveOptions(c2=Choice.OFF)))
    assert store.load(backend.identity) == record
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize(
    "mutation", ["version", "extra", "bound", "duplicate", "oversized", "rule"]
)
def test_invalid_or_stale_records_cannot_enable_features(mutation: str) -> None:
    data = encode(record_for(CachedBackend()))
    if mutation == "version":
        data = data.replace(b"version = 2", b"version = 1")
    elif mutation == "extra":
        data += b"\n[extra]\nx = y\n"
    elif mutation == "bound":
        data = data.replace(b"eviction_sectors = 16", b"eviction_sectors = 999999")
    elif mutation == "duplicate":
        data += b"\n[cache]\noutcome = no\n"
    elif mutation == "rule":
        data = data.replace(b"outcome = yes", b"outcome = inconclusive")
    else:
        data = b" " * 65537
    with pytest.raises(ValueError):
        decode(data)


def test_unknown_and_c2_read_format_results_select_conservative_strategy() -> None:
    backend = CachedBackend()
    record = record_for(backend)
    inconclusive = CacheDetection(unknown())
    result = replace(
        record.detection,
        cache=inconclusive,
        accurate_stream=unknown(),
        c2_reliable=Finding(Outcome.YES, "Observed covered errors"),
        c2_cache=inconclusive,
    )
    strategy = select_strategy(DriveRecord(result))
    assert (
        strategy.cache_rule is None
        and strategy.secure.align_reads
        and not strategy.secure.use_c2
    )
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert not configure(drive, DriveRecord(result)).info.supports_fresh_reads
    with pytest.raises(ValueError):
        configure(drive, replace(record, detection=replace(result, identity=None)))


@pytest.mark.parametrize("scope", [(), (None,), (None, 1765, 2823, 4234)])
def test_saved_cache_rule_preserves_tested_requests(
    scope: tuple[int | None, ...],
) -> None:
    record = record_for(CachedBackend())
    assert record.detection.cache.rule is not None
    cache = replace(
        record.detection.cache,
        rule=replace(record.detection.cache.rule, tested_speeds=scope),
    )
    record = replace(record, detection=replace(record.detection, cache=cache))
    assert decode(encode(record)).detection.cache.rule == cache.rule


def test_old_detected_rules_require_new_detection() -> None:
    data = encode(record_for(CachedBackend())).replace(b"tested_speeds = []\n", b"")
    with pytest.raises(ValueError, match="fields"):
        decode(data)


def test_saved_detection_cannot_claim_unrestricted_speed_coverage() -> None:
    record = record_for(CachedBackend())
    assert record.detection.cache.rule is not None
    cache = replace(
        record.detection.cache,
        rule=replace(record.detection.cache.rule, tested_speeds=None),
    )
    with pytest.raises(ValueError, match="require tested"):
        encode(replace(record, detection=replace(record.detection, cache=cache)))
    data = encode(record).replace(b"tested_speeds = []", b"tested_speeds = null")
    with pytest.raises(ValueError, match="cache-tested"):
        decode(data)


@pytest.mark.parametrize("obsolete", [False, True])
def test_invalid_saved_detection_does_not_block_retesting(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, obsolete: bool
) -> None:
    backend = CachedBackend()
    assert backend.identity is not None
    store = CapabilityStore(tmp_path)
    data = encode(record_for(backend))
    if obsolete:
        data = data.replace(b"tested_speeds = []\n", b"")
    else:
        data = b"not a drive detection record"
    path = store.path(backend.identity)
    path.write_bytes(data)

    assert store.load(backend.identity) is None
    assert path.read_bytes() == data
    assert "Could not load saved drive tests" in caplog.text

    store.save(record_for(backend))
    assert store.load(backend.identity) == record_for(backend)
