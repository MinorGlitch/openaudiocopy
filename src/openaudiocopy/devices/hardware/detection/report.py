"""Readable detection conclusions; assumptions stay apart from measurements."""

from dataclasses import asdict

from openaudiocopy.persistence.documents import report_header

from ..capabilities import CacheMethod
from .model import DriveDetection, DriveRecord, Outcome
from .strategy import CacheRuleOrigin, select_strategy


def detection_summary(result: DriveDetection) -> dict[str, object]:
    strategy = select_strategy(DriveRecord(result))
    rule = result.cache.rule
    cache = "unproven"
    if rule is not None:
        cache = "not_required" if rule.method == CacheMethod.UNCACHED else "verified"
    elif strategy.cache_rule_origin == CacheRuleOrigin.ASSUMED:
        cache = "assumed"

    return {
        "drive": result.identity.model if result.identity else "Unidentified",
        "cache_clearing": cache,
        "sample_positioning": {
            Outcome.YES: "consistent",
            Outcome.NO: "alignment_required",
            Outcome.INCONCLUSIVE: "unproven",
        }[result.accurate_stream.outcome],
        "c2_support": result.c2_support.outcome.value,
    }


def detection_document(record: DriveRecord) -> dict[str, object]:
    result = record.detection
    strategy = select_strategy(record)
    origin = strategy.cache_rule_origin

    return {
        **report_header("drive-detection"),
        "completed_at": result.completed_at,
        "summary": detection_summary(result),
        "identity": asdict(result.identity) if result.identity is not None else None,
        "media_fingerprint": result.media_fingerprint,
        "detector_version": result.version,
        "settings": asdict(record.options),
        # What these results and settings hand to reading. A floored or assumed
        # cache rule appears here and never among the measurements.
        "strategy": {
            "cache_rule": asdict(strategy.cache_rule) if strategy.cache_rule else None,
            "cache_rule_origin": origin.value if origin else None,
            "use_c2": strategy.secure.use_c2,
            "notes": list(strategy.notes),
        },
        "measurements": {
            "cache": asdict(result.cache),
            "accurate_stream": asdict(result.accurate_stream),
            "c2_support": asdict(result.c2_support),
            "selectable_speeds": asdict(result.selectable_speeds)
            if result.selectable_speeds
            else None,
        },
    }
