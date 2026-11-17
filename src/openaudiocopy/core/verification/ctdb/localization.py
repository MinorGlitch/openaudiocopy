"""Read-only parity analysis for CTDB's per-track difference report."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.repair.ctdb.analysis import RepairPlan, analyze
from openaudiocopy.core.repair.ctdb.records import (
    LANES,
    MAX_RECOVERY_BYTES,
    RecoveryRecord,
)

from .accumulator import CTDBAccumulator
from .model import (
    CTDBDatabase,
    CTDBDifferenceRegion,
    CTDBEntry,
    CTDBLocalization,
    CTDBPassResult,
    CTDBTrackDifference,
    CTDBTrackMatch,
)

type RecoveryLoader = Callable[[CTDBEntry, CancellationToken], RecoveryRecord]


class RecoveryUnavailable(Exception):
    """An adapter could not retrieve a usable recovery record."""


@dataclass(frozen=True, slots=True)
class LocalizationBudget:
    max_entries: int = 16
    max_bytes: int = 32 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.max_entries < 0 or self.max_bytes < 0:
            raise ValueError("CTDB localization limits must not be negative")


DEFAULT_LOCALIZATION_BUDGET = LocalizationBudget()


def _regions(words: tuple[int, ...]) -> tuple[CTDBDifferenceRegion, ...]:
    """Coalesce exactly as CDRepairFix does at its initial 5,880-word distance.

    Keeping the first and last word of each group preserves later coalescing
    without storing every correction in the extraction manifest.
    """
    regions = []
    for word in words:
        if regions and word - (regions[-1].end_word - 1) < 5880:
            regions[-1] = replace(regions[-1], end_word=word + 1)
        else:
            regions.append(CTDBDifferenceRegion(word, word + 1))
    return tuple(regions)


def _apply_track_results(
    result: CTDBPassResult,
    audio: CTDBAccumulator,
    plan: RepairPlan,
) -> CTDBPassResult:
    disc = audio.disc
    boundaries = (
        *((disc.start_sector + sector) * 588 * 2 for sector in disc.offsets),
        (disc.start_sector + disc.sectors) * 588 * 2,
    )
    tracks = []
    for index, track in enumerate(result.tracks):
        start, end = boundaries[index : index + 2]
        words = tuple(
            change.word - start
            for change in plan.corrections
            if start <= change.word < end
        )
        # A parity comparison replaces the CRC-only result for the same entry;
        # it must never contribute its confidence twice.
        matches = tuple(m for m in track.matches if m.entry_id != plan.entry_id)
        differences = tuple(d for d in track.differences if d.entry_id != plan.entry_id)
        if words:
            differences += (
                CTDBTrackDifference(
                    entry_id=plan.entry_id,
                    confidence=plan.confidence,
                    offset_frames=plan.offset_frames,
                    affected_samples=len(words),
                    regions=_regions(words),
                    recovery_sha256=plan.recovery_sha256,
                ),
            )
        else:
            matches += (
                CTDBTrackMatch(
                    entry_id=plan.entry_id,
                    confidence=plan.confidence,
                    offset_frames=plan.offset_frames,
                    basis="recovery",
                ),
            )
        tracks.append(
            replace(
                track,
                status=(
                    VerificationStatus.VERIFIED
                    if matches
                    else VerificationStatus.MISMATCH
                ),
                detail="Differences localized by recovery signatures and CRC",
                matches=matches,
                differences=differences,
            )
        )
    return replace(result, tracks=tuple(tracks))


def localize_passes(
    audio: dict[ReadPass, CTDBAccumulator],
    database: CTDBDatabase,
    results: dict[ReadPass, CTDBPassResult],
    cancel: CancellationToken,
    loader: RecoveryLoader,
    budget: LocalizationBudget,
) -> dict[ReadPass, CTDBPassResult]:
    """Analyze each reference once per pass, sharing only downloaded parity.

    The live accumulator already contains the needed syndromes. No PCM is read,
    retained, modified, or published here. Budget omissions and retrieval failures
    remain unverified and do not invalidate completed extraction.
    """
    outcomes = dict(results)
    used_entries = 0
    used_bytes = 0
    entries = sorted(database.entries, key=lambda e: (-e.confidence, e.identifier))
    for entry in entries:
        cancel.check()
        if entry.confidence <= 0 or not entry.recovery_url:
            continue
        needed = tuple(
            kind
            for kind in audio
            if not any(m.entry_id == entry.identifier for m in outcomes[kind].matches)
        )
        if not needed:
            continue

        size = LANES * (entry.recovery_symbols or len(entry.syndrome)) * 2
        record = None
        unavailable: CTDBLocalization | None = None
        if (
            len(entry.syndrome) < 4
            or len(entry.syndrome) % 2
            or size > MAX_RECOVERY_BYTES
        ):
            unavailable = CTDBLocalization(
                entry.identifier,
                "unavailable",
                "The reference has no supported recovery signature",
            )
        elif used_entries >= budget.max_entries or used_bytes + size > budget.max_bytes:
            unavailable = CTDBLocalization(
                entry.identifier,
                "limited",
                "The automatic difference-analysis budget was reached",
            )
        else:
            used_entries += 1
            used_bytes += size
            try:
                record = loader(entry, cancel)
                if record.entry != entry:
                    raise ValueError("Recovery record belongs to another reference")
            except (RecoveryUnavailable, ValueError, OSError) as error:
                unavailable = CTDBLocalization(
                    entry.identifier, "unavailable", str(error)
                )

        for kind in needed:
            cancel.check()
            outcome = unavailable
            if record is not None:
                try:
                    plan = analyze(audio[kind], record, cancel)
                except ValueError as error:
                    outcome = CTDBLocalization(
                        entry.identifier,
                        "unresolved",
                        str(error),
                        record.source_sha256,
                    )
                else:
                    outcomes[kind] = _apply_track_results(
                        outcomes[kind], audio[kind], plan
                    )
                    outcome = CTDBLocalization(
                        entry.identifier,
                        "localized",
                        recovery_sha256=record.source_sha256,
                    )
            assert outcome is not None
            outcomes[kind] = replace(
                outcomes[kind],
                localization=outcomes[kind].localization + (outcome,),
            )
    return outcomes
