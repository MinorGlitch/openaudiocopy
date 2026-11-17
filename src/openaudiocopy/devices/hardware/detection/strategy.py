"""Detection results and explicit assumptions directly select the reading strategy."""

from dataclasses import dataclass

from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.core.models.units import SectorCount

from ..capabilities import CacheMethod, CacheRule
from ..drive import HardwareDrive
from .model import CacheChoice, Choice, DriveRecord, Outcome


@dataclass(frozen=True, slots=True)
class ReadingStrategy:
    cache_rule: CacheRule | None
    secure: SecureSettings
    notes: tuple[str, ...]


def _supported(outcome: Outcome, declared: bool) -> bool:
    if outcome == Outcome.INCONCLUSIVE:
        return declared

    return outcome == Outcome.YES


def select_strategy(
    record: DriveRecord, *, declared: SecureSettings | None = None
) -> ReadingStrategy:
    """Explicit choices, then conclusive findings, then adapter guarantees."""
    result, options = record.detection, record.options
    notes: list[str] = []
    declared_c2 = declared is not None and declared.use_c2
    use_c2 = _supported(result.c2_support.outcome, declared_c2) and (
        options.c2 == Choice.ON
        or options.c2 == Choice.AUTO
        and result.c2_reliable.outcome != Outcome.NO
    )
    if (
        use_c2
        and options.c2 == Choice.AUTO
        and options.cache == CacheChoice.AUTO
        and result.cache.rule is not None
        and result.c2_cache.rule is not None
        and result.read_timings is not None
        and result.read_timings.pcm_faster
    ):
        use_c2 = False
        notes.append("PCM measured faster for both individual and grouped secure reads")
    cache = result.c2_cache if use_c2 else result.cache
    rule = cache.rule
    declared_cache = (
        declared is not None and cache.caching.outcome == Outcome.INCONCLUSIVE
    )
    if options.cache == CacheChoice.UNCACHED:
        rule = CacheRule(CacheMethod.UNCACHED)
        notes.append("Assumption: this read path does not cache audio")
    elif options.cache == CacheChoice.DISPLACE:
        rule = CacheRule(
            CacheMethod.DISPLACE,
            SectorCount(options.eviction_sectors),
            SectorCount(options.read_ahead_sectors),
        )
        notes.append(
            "Assumption: the chosen displacement and read-ahead bounds suffice"
        )
    elif use_c2 and rule is None and not declared_cache:
        use_c2 = False
        cache = result.cache
        rule = result.cache.rule
        declared_cache = (
            declared is not None and cache.caching.outcome == Outcome.INCONCLUSIVE
        )
        notes.append("C2 disabled because its cache behavior is inconclusive")
    if rule is None:
        if declared_cache:
            notes.append("Using cache handling guaranteed by the source adapter")
        else:
            notes.append(
                "Secure extraction needs a usable cache result "
                "or explicit cache settings"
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
    if options.c2 == Choice.ON:
        notes.append(
            "Assumption: C2 pointers are reliable; command support is still required"
        )
    if use_c2 and result.c2_reliable.outcome == Outcome.INCONCLUSIVE:
        notes.append(
            "C2 error reporting is unproven; clean reads rely on the drive's pointers"
        )
    if use_c2 and declared_c2 and result.c2_support.outcome == Outcome.INCONCLUSIVE:
        notes.append("Using C2 handling guaranteed by the source adapter")
    return ReadingStrategy(
        rule,
        SecureSettings(
            align_reads=not accurate,
            bypass_cache=(
                rule.method == CacheMethod.DISPLACE
                if rule is not None
                else declared_cache and declared is not None and declared.bypass_cache
            ),
            use_c2=use_c2,
        ),
        tuple(notes),
    )


def configure(drive: HardwareDrive, record: DriveRecord) -> HardwareDrive:
    if record.detection.identity != drive.identity or drive.identity is None:
        raise ValueError(
            "Detection belongs to a different or unidentified drive/read path"
        )
    strategy = select_strategy(record, declared=drive.declared_features)
    return drive.with_read_features(strategy.cache_rule, strategy.secure)
