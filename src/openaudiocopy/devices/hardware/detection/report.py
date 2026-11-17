"""Readable detection conclusions derived only from measured findings."""

from dataclasses import asdict

from openaudiocopy.persistence.documents import report_header

from ..capabilities import CacheMethod
from .model import DriveDetection, DriveRecord, Outcome
from .strategy import select_strategy


def detection_summary(result: DriveDetection) -> dict[str, object]:
    rule = result.cache.rule
    cache = "unproven"
    if rule is not None:
        cache = "not_required" if rule.method == CacheMethod.UNCACHED else "verified"

    strategy = select_strategy(DriveRecord(result))
    c2_use = strategy.secure.use_c2
    reason = result.c2_support.reason
    if result.c2_support.outcome == Outcome.YES:
        reason = result.c2_reliable.reason
        if result.c2_cache.rule is None and result.c2_reliable.outcome != Outcome.NO:
            reason = "C2 cache clearing was not established"
        if (
            result.read_timings is not None
            and result.read_timings.pcm_faster
            and strategy.notes
        ):
            reason = strategy.notes[0]

    summary: dict[str, object] = {
        "drive": result.identity.model if result.identity else "Unidentified",
        "cache_clearing": cache,
        "sample_positioning": {
            Outcome.YES: "consistent",
            Outcome.NO: "alignment_required",
            Outcome.INCONCLUSIVE: "unproven",
        }[result.accurate_stream.outcome],
        "c2_support": result.c2_support.outcome.value,
        "c2_auto_use": "enabled" if c2_use else "disabled",
    }
    if not c2_use or result.c2_reliable.outcome != Outcome.YES:
        summary["c2_reason"] = reason
    return summary


def detection_document(record: DriveRecord) -> dict[str, object]:
    result = record.detection
    return {
        **report_header("drive-detection"),
        "completed_at": result.completed_at,
        "summary": detection_summary(result),
        "identity": asdict(result.identity) if result.identity is not None else None,
        "media_fingerprint": result.media_fingerprint,
        "detector_version": result.version,
        "settings": asdict(record.options),
        "measurements": {
            "cache": asdict(result.cache),
            "accurate_stream": asdict(result.accurate_stream),
            "c2_support": asdict(result.c2_support),
            "c2_reliable": asdict(result.c2_reliable),
            "c2_cache": asdict(result.c2_cache),
            "read_timings": asdict(result.read_timings)
            if result.read_timings
            else None,
        },
    }
