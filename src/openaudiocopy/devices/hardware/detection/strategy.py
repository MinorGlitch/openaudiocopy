"""Detection results and explicit assumptions directly select the reading strategy."""

from dataclasses import dataclass, replace
from enum import StrEnum

from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SectorCount

from ..capabilities import CacheMethod, CacheRule
from ..drive import HardwareDrive
from .model import CacheChoice, Choice, DriveRecord, Outcome

# EAC clears a caching drive's buffer with a fixed 500-sector read. A measured
# bound below that rests on a few timing comparisons from one disc. A bound that
# is too small lets a cached answer count as a second read, while one that is
# too large only costs time. 512 is the cache test's result just above 500.
MIN_EVICTION_SECTORS = SectorCount(512)

# Used when the cache test was inconclusive, so that secure reading is not
# blocked. It is an assumption for reading and never a detection result.
ASSUMED_CACHE_RULE = CacheRule(
    method=CacheMethod.DISPLACE,
    eviction_sectors=MIN_EVICTION_SECTORS,
    read_ahead_sectors=SectorCount(0),
)


class CacheRuleOrigin(StrEnum):
    MEASURED = "measured"
    USER_CHOICE = "user_choice"
    # The cache could not be measured and ASSUMED_CACHE_RULE stands in.
    ASSUMED = "assumed"


@dataclass(frozen=True, slots=True)
class ReadingStrategy:
    cache_rule: CacheRule | None
    cache_rule_origin: CacheRuleOrigin | None
    secure: SecureSettings
    notes: tuple[str, ...]


def _supported(outcome: Outcome, declared: bool) -> bool:
    if outcome == Outcome.INCONCLUSIVE:
        return declared

    return outcome == Outcome.YES


def with_eviction_floor(rule: CacheRule) -> CacheRule:
    """The rule handed to reading; the measured rule itself is left unchanged."""
    if (
        rule.method != CacheMethod.DISPLACE
        or rule.eviction_sectors >= MIN_EVICTION_SECTORS
    ):
        return rule

    return replace(rule, eviction_sectors=MIN_EVICTION_SECTORS)


def select_strategy(
    record: DriveRecord, *, declared: SecureSettings | None = None
) -> ReadingStrategy:
    """Explicit choices, then conclusive findings, then adapter guarantees."""
    result, options = record.detection, record.options
    notes: list[str] = []

    # C2 is the user's choice wherever the read path delivers the pointers.
    # With it, one unflagged read delivers a block without a second read.
    c2_supported = _supported(
        result.c2_support.outcome, declared is not None and declared.use_c2
    )
    use_c2 = options.use_c2 and c2_supported
    if options.use_c2 and not c2_supported:
        notes.append("C2 is not used: the drive did not return C2 error pointers")

    cache = result.cache
    rule = cache.rule
    origin = CacheRuleOrigin.MEASURED if rule is not None else None
    declared_cache = (
        declared is not None and cache.caching.outcome == Outcome.INCONCLUSIVE
    )
    if options.cache == CacheChoice.UNCACHED:
        rule = CacheRule(CacheMethod.UNCACHED)
        origin = CacheRuleOrigin.USER_CHOICE
        notes.append("Assumption: this read path does not cache audio")
    elif options.cache == CacheChoice.DISPLACE:
        rule = CacheRule(
            CacheMethod.DISPLACE,
            SectorCount(options.eviction_sectors),
            SectorCount(options.read_ahead_sectors),
        )
        origin = CacheRuleOrigin.USER_CHOICE
        notes.append(
            "Assumption: the chosen displacement and read-ahead bounds suffice"
        )

    if rule is None and declared_cache:
        notes.append("Using cache handling guaranteed by the source adapter")
    elif rule is None and cache.caching.outcome == Outcome.INCONCLUSIVE:
        rule = ASSUMED_CACHE_RULE
        origin = CacheRuleOrigin.ASSUMED
        notes.append(
            "Cache behavior could not be measured; assuming the drive caches "
            f"and clearing with {ASSUMED_CACHE_RULE.eviction_sectors} sectors"
        )
    elif rule is None:
        # Caching was observed but no tested window cleared it, so the
        # assumed window would contradict what was measured.
        notes.append(
            "Secure extraction needs a usable cache result or explicit cache settings"
        )
    elif origin == CacheRuleOrigin.MEASURED:
        measured = rule
        rule = with_eviction_floor(measured)
        if rule != measured:
            notes.append(
                f"Measured cache clearing of {measured.eviction_sectors} sectors "
                f"raised to the {MIN_EVICTION_SECTORS}-sector minimum for reading"
            )

    accurate = _supported(
        result.accurate_stream.outcome,
        declared is not None and not declared.align_reads,
    )
    if options.accurate_stream != Choice.AUTO:
        accurate = options.accurate_stream == Choice.ON
        notes.append(
            f"Assumption: accurate stream is {'enabled' if accurate else 'disabled'}"
        )
    elif (
        declared is not None and result.accurate_stream.outcome == Outcome.INCONCLUSIVE
    ):
        notes.append("Using sample positioning guaranteed by the source adapter")

    return ReadingStrategy(
        cache_rule=rule,
        cache_rule_origin=origin,
        secure=SecureSettings(
            align_reads=not accurate,
            bypass_cache=(
                rule.method == CacheMethod.DISPLACE
                if rule is not None
                else declared_cache and declared is not None and declared.bypass_cache
            ),
            use_c2=use_c2,
        ),
        notes=tuple(notes),
    )


def configure(drive: HardwareDrive, record: DriveRecord) -> HardwareDrive:
    if record.detection.identity != drive.identity or drive.identity is None:
        raise ValueError(
            "Detection belongs to a different or unidentified drive/read path"
        )
    strategy = select_strategy(record, declared=drive.declared_features)
    selectable = record.detection.selectable_speeds

    return drive.with_read_features(
        strategy.cache_rule,
        strategy.secure,
        selectable_speeds=selectable.rates if selectable is not None else None,
    )
