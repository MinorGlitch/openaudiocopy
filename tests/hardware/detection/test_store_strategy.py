from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SectorCount
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.capabilities import CacheMethod, CacheRule
from openaudiocopy.devices.hardware.detection.model import (
    CacheDetection,
    DriveDetection,
    DriveOptions,
    DriveRecord,
    Finding,
    Outcome,
    unknown,
)
from openaudiocopy.devices.hardware.detection.store import (
    MAX_BYTES,
    CapabilityStore,
    decode,
    encode,
)
from openaudiocopy.devices.hardware.detection.strategy import (
    ASSUMED_CACHE_RULE,
    MIN_EVICTION_SECTORS,
    CacheRuleOrigin,
    chosen_options,
    configure,
    detected_features,
    select_strategy,
)

from ..cache_fakes import CachedBackend


def record_for(backend: CachedBackend) -> DriveRecord:
    cache = CacheDetection(
        Finding(Outcome.YES, "Fixture cache", 9),
        CacheRule(CacheMethod.DISPLACE, SectorCount(16)),
    )
    return DriveRecord(
        DriveDetection(
            backend.identity,
            "2026-10-27T00:00:00+00:00",
            "a" * 64,
            cache,
            Finding(Outcome.YES, "Fixture overlap", 18),
            Finding(Outcome.YES, "Fixture C2 payload", 3),
        )
    )


def test_native_cfg_roundtrip_keeps_facts_and_assumptions_separate(
    tmp_path: Path,
) -> None:
    backend = CachedBackend()
    record = replace(
        record_for(backend),
        options=DriveOptions(accurate_stream=False, caches_audio=False, use_c2=True),
    )
    store = CapabilityStore(tmp_path)
    store.save(record)
    assert store.load(backend.identity) == record
    assert decode(encode(record)) == record
    text = next(tmp_path.glob("*.cfg")).read_text()
    assert "[cache]" in text and "[settings]" in text and "caches_audio = False" in text
    strategy = select_strategy(record)
    assert (
        strategy.cache_rule is not None
        and strategy.cache_rule.method == CacheMethod.UNCACHED
    )
    # As in EAC, reading without accurate stream has no C2 mode.
    assert strategy.secure.align_reads and not strategy.secure.use_c2
    assert strategy.notes == (
        "Your choice: accurate stream is off",
        "C2 is not used: the drive has no accurate stream",
        "Your choice: the drive does not cache audio",
    )
    assert record.detection.cache.caching.outcome == Outcome.YES


@pytest.mark.parametrize("chosen", [False, True])
@pytest.mark.parametrize("support", list(Outcome))
def test_c2_is_used_when_the_user_chose_it_and_the_drive_returns_it(
    chosen: bool, support: Outcome
) -> None:
    record = record_for(CachedBackend())
    record = replace(
        record,
        detection=replace(
            record.detection, c2_support=Finding(support, "Command test")
        ),
        options=DriveOptions(use_c2=chosen),
    )

    strategy = select_strategy(record)

    assert strategy.secure.use_c2 == (chosen and support == Outcome.YES)
    # Reads with and without C2 pointers clear the cache by the same rule.
    measured = record.detection.cache.rule
    assert measured is not None
    assert strategy.cache_rule == replace(
        measured, eviction_sectors=MIN_EVICTION_SECTORS
    )
    not_returned = "C2 is not used: the drive did not return C2 error pointers"
    assert (not_returned in strategy.notes) == (chosen and support != Outcome.YES)


def test_c2_is_off_until_the_user_chooses_it() -> None:
    assert not DriveOptions().use_c2
    assert not select_strategy(record_for(CachedBackend())).secure.use_c2


def test_adapter_guarantee_stands_in_for_an_untested_c2_command() -> None:
    record = record_for(CachedBackend())
    untested = replace(
        record,
        detection=replace(record.detection, c2_support=unknown()),
        options=DriveOptions(use_c2=True),
    )
    declared = SecureSettings(align_reads=False, bypass_cache=True, use_c2=True)

    assert not select_strategy(untested).secure.use_c2
    assert select_strategy(untested, declared=declared).secure.use_c2


def measured_rule_record(eviction_sectors: int) -> DriveRecord:
    record = record_for(CachedBackend())
    cache = CacheDetection(
        record.detection.cache.caching,
        CacheRule(
            method=CacheMethod.DISPLACE,
            eviction_sectors=SectorCount(eviction_sectors),
            read_ahead_sectors=SectorCount(32),
            max_read_sectors=SectorCount(27),
        ),
    )
    return replace(record, detection=replace(record.detection, cache=cache))


@pytest.mark.parametrize("use_c2", [False, True])
@pytest.mark.parametrize("measured_sectors", [1, 32, 511])
def test_measured_eviction_below_the_floor_is_raised_for_reading(
    measured_sectors: int, use_c2: bool
) -> None:
    record = measured_rule_record(measured_sectors)
    record = replace(record, options=DriveOptions(use_c2=use_c2))
    measured = record.detection.cache.rule
    assert measured is not None

    strategy = select_strategy(record)

    assert MIN_EVICTION_SECTORS == 512
    assert strategy.secure.use_c2 == use_c2
    assert strategy.cache_rule == replace(measured, eviction_sectors=SectorCount(512))
    assert strategy.cache_rule_origin == CacheRuleOrigin.MEASURED
    assert strategy.notes == (
        f"Measured cache clearing of {measured_sectors} sectors "
        "raised to the 512-sector minimum for reading",
    )
    # The saved result keeps what was measured.
    assert record.detection.cache.rule == measured
    assert measured.eviction_sectors == measured_sectors
    assert decode(encode(record)).detection.cache.rule == measured


@pytest.mark.parametrize("measured_sectors", [512, 513, 8192])
def test_measured_eviction_at_or_above_the_floor_is_used_unchanged(
    measured_sectors: int,
) -> None:
    record = measured_rule_record(measured_sectors)

    strategy = select_strategy(record)

    assert strategy.cache_rule == record.detection.cache.rule
    assert strategy.cache_rule_origin == CacheRuleOrigin.MEASURED
    assert strategy.notes == ()


def test_eviction_floor_reaches_the_configured_drive() -> None:
    backend = CachedBackend()
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    record = record_for(backend)
    assert record.detection.cache.rule is not None
    assert record.detection.cache.rule.eviction_sectors == 16

    configured = configure(drive, record)

    # Two eviction extents and three of this drive's 8-sector commands.
    assert configured.info.fresh_sweep_sectors == 2 * 512 + 3 * 8


def test_the_caching_box_overrides_what_detection_found() -> None:
    record = measured_rule_record(32)
    uncached = CacheDetection(
        Finding(Outcome.NO, "Uncached fixture"), CacheRule(CacheMethod.UNCACHED)
    )
    measured_uncached = replace(
        record, detection=replace(record.detection, cache=uncached)
    )

    # Detected as not caching: nothing is cleared, and no floor applies.
    strategy = select_strategy(measured_uncached)
    assert strategy.cache_rule == CacheRule(CacheMethod.UNCACHED)
    assert strategy.notes == ()

    # Ticked by the user: there is no measured window, so the assumed one is used.
    ticked = replace(measured_uncached, options=DriveOptions(caches_audio=True))
    strategy = select_strategy(ticked)
    assert strategy.cache_rule == ASSUMED_CACHE_RULE
    assert strategy.cache_rule_origin == CacheRuleOrigin.USER_CHOICE
    assert strategy.secure.bypass_cache

    # Ticking a box detection already ticked changes nothing.
    same = replace(record, options=DriveOptions(caches_audio=True))
    assert select_strategy(same) == select_strategy(record)

    # Unticked by the user on a caching drive.
    unticked = replace(record, options=DriveOptions(caches_audio=False))
    strategy = select_strategy(unticked)
    assert strategy.cache_rule == CacheRule(CacheMethod.UNCACHED)
    assert strategy.cache_rule_origin == CacheRuleOrigin.USER_CHOICE
    assert strategy.notes == ("Your choice: the drive does not cache audio",)


def test_boxes_left_as_detected_stay_undecided() -> None:
    record = record_for(CachedBackend())
    assert detected_features(record) == (True, True)

    unchanged = chosen_options(
        record, accurate_stream=True, caches_audio=True, use_c2=False
    )
    assert unchanged == DriveOptions()

    changed = chosen_options(
        record, accurate_stream=False, caches_audio=True, use_c2=True
    )
    assert changed == DriveOptions(accurate_stream=False, use_c2=True)

    inconclusive = replace(
        record,
        detection=replace(
            record.detection,
            cache=CacheDetection(unknown()),
            accurate_stream=unknown(),
        ),
    )
    # An unmeasured cache is treated as a cache, and an untested accurate
    # stream as present, as reading treats them.
    assert detected_features(inconclusive) == (True, True)
    shifted = replace(
        record,
        detection=replace(
            record.detection,
            accurate_stream=Finding(Outcome.NO, "Observed shifted reads"),
        ),
    )
    assert detected_features(shifted) == (False, True)
    # Reading then synchronises its reads and, as in EAC, uses no C2.
    with_c2 = replace(shifted, options=DriveOptions(use_c2=True))
    strategy = select_strategy(with_c2)
    assert strategy.secure.align_reads and not strategy.secure.use_c2
    assert "C2 is not used: the drive has no accurate stream" in strategy.notes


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
        ),
        options=DriveOptions(use_c2=True),
    )

    assert configure(source, record).secure_settings == declared
    assert record.detection.accurate_stream.outcome == Outcome.INCONCLUSIVE

    explicit = replace(
        record,
        options=DriveOptions(accurate_stream=False, caches_audio=False),
    )
    changed = configure(source, explicit)
    assert changed.secure_settings == SecureSettings(
        align_reads=True, bypass_cache=False, use_c2=False
    )
    # Leaving the boxes as detected retains the adapter's original guarantees.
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
    # A rejected C2 command is not overruled by the user's choice.
    assert configure(source, conclusive).secure_settings == changed.secure_settings


@pytest.mark.parametrize("field", ["model", "firmware", "transport", "connection"])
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
        store.save(replace(record, options=DriveOptions(use_c2=True)))
    assert store.load(backend.identity) == record
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize(
    "mutation", ["version", "extra", "bound", "duplicate", "oversized", "rule"]
)
def test_invalid_or_stale_records_cannot_enable_features(mutation: str) -> None:
    data = encode(record_for(CachedBackend()))
    if mutation == "version":
        data = data.replace(b"version = 5", b"version = 4")
    elif mutation == "extra":
        data += b"\n[extra]\nx = y\n"
    elif mutation == "bound":
        data = data.replace(b"eviction_sectors = 16", b"eviction_sectors = 999999")
    elif mutation == "duplicate":
        data += b"\n[cache]\noutcome = no\n"
    elif mutation == "rule":
        data = data.replace(b"outcome = yes", b"outcome = inconclusive")
    else:
        data = b" " * (MAX_BYTES + 1)
    with pytest.raises(ValueError):
        decode(data)


def test_unmeasured_cache_selects_a_labelled_assumed_rule() -> None:
    backend = CachedBackend()
    record = record_for(backend)
    inconclusive = CacheDetection(unknown())
    result = replace(record.detection, cache=inconclusive, accurate_stream=unknown())

    strategy = select_strategy(DriveRecord(result))

    assert strategy.cache_rule == ASSUMED_CACHE_RULE
    assert strategy.cache_rule == CacheRule(
        CacheMethod.DISPLACE, SectorCount(512), SectorCount(0)
    )
    assert strategy.cache_rule_origin == CacheRuleOrigin.ASSUMED
    # The alignment comparison could not run either; as in EAC that leaves
    # accurate stream assumed.
    assert not strategy.secure.align_reads and strategy.secure.bypass_cache
    assert not strategy.secure.use_c2
    assert strategy.notes == (
        "Accurate stream could not be tested and is assumed, as in EAC",
        "Cache behavior could not be measured; assuming the drive caches "
        "and clearing with 512 sectors",
    )

    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    configured = configure(drive, DriveRecord(result))
    assert configured.info.supports_fresh_reads
    assert configured.info.requires_cache_bypass
    # Nothing assumed is written back as a measurement.
    assert result.cache == inconclusive
    assert decode(encode(DriveRecord(result))).detection.cache == inconclusive
    with pytest.raises(ValueError):
        configure(drive, replace(record, detection=replace(result, identity=None)))


def test_observed_caching_without_a_rule_is_not_covered_by_the_assumption() -> None:
    backend = CachedBackend()
    record = record_for(backend)
    uncleared = CacheDetection(
        Finding(Outcome.YES, "Caching detected, but no tested method worked", 18)
    )
    result = replace(record.detection, cache=uncleared)

    strategy = select_strategy(DriveRecord(result))

    assert strategy.cache_rule is None
    assert strategy.cache_rule_origin is None
    assert not strategy.secure.use_c2
    assert (
        "Secure extraction needs a usable cache result: run detection again, "
        "or untick 'Drive caches audio data' to read without clearing" in strategy.notes
    )
    drive = HardwareService(backend).load(backend.info.identifier, CancellationToken())
    assert not configure(drive, DriveRecord(result)).info.supports_fresh_reads


def test_explicit_cache_choice_replaces_the_assumed_rule() -> None:
    record = record_for(CachedBackend())
    result = replace(record.detection, cache=CacheDetection(unknown()))
    uncached = DriveRecord(result, DriveOptions(caches_audio=False))

    strategy = select_strategy(uncached)

    assert strategy.cache_rule == CacheRule(CacheMethod.UNCACHED)
    assert strategy.cache_rule_origin == CacheRuleOrigin.USER_CHOICE
    assert not any("could not be measured" in note for note in strategy.notes)


def test_records_without_a_field_require_new_detection() -> None:
    data = encode(record_for(CachedBackend())).replace(b"use_c2 = False\n", b"")
    with pytest.raises(ValueError, match="fields"):
        decode(data)


def test_a_c2_choice_is_prepared_for_saving_with_other_settings(
    tmp_path: Path,
) -> None:
    backend = CachedBackend()
    store = CapabilityStore(tmp_path)
    record = record_for(backend)
    chosen = replace(record, options=DriveOptions(use_c2=True))

    path, data = store.prepare(chosen)

    assert backend.identity is not None
    assert path == store.path(backend.identity)
    assert decode(data) == chosen
    assert not path.exists()


@pytest.mark.parametrize("obsolete", [False, True])
def test_invalid_saved_detection_does_not_block_retesting(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, obsolete: bool
) -> None:
    backend = CachedBackend()
    assert backend.identity is not None
    store = CapabilityStore(tmp_path)
    data = encode(record_for(backend))
    if obsolete:
        data = data.replace(b"version = 5", b"version = 4")
    else:
        data = b"not a drive detection record"
    path = store.path(backend.identity)
    path.write_bytes(data)

    assert store.load(backend.identity) is None
    assert path.read_bytes() == data
    assert "Could not load saved drive tests" in caplog.text

    store.save(record_for(backend))
    assert store.load(backend.identity) == record_for(backend)
