"""Validate candidate audio, including the parts excluded by database checksums."""

from dataclasses import dataclass

from openaudiocopy.application.repair_model import RepairContext, RepairProposal
from openaudiocopy.application.repair_prepare import assess_repair
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.models.units import (
    SampleFrameOffset,
    SampleFramePosition,
    SampleRange,
)
from openaudiocopy.core.models.verification import (
    VerificationResult,
    VerificationStatus,
)
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.core.verification.ctdb.accumulator import CTDBAccumulator
from openaudiocopy.core.verification.ctdb.disc import STRIDE_FRAMES, disc_geometry
from openaudiocopy.core.verification.ctdb.records import (
    MAX_DATABASE_BYTES,
    parse_database,
)
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import TransportError
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.repair_audio import blocks

from .candidates import CandidateAudio


@dataclass(frozen=True, slots=True)
class CheckedCandidate:
    method: str
    coverage: tuple[SampleRange, ...]
    accuraterip: tuple[tuple[int, VerificationResult], ...] = ()
    repair: RepairProposal | None = None


def covers(
    checked: tuple[SampleRange, ...], uncertain: tuple[SampleRange, ...]
) -> bool:
    for interval in uncertain:
        cursor = interval.start
        for window in sorted(checked, key=lambda item: item.start):
            if window.start <= cursor < window.end:
                cursor = window.end
            if cursor >= interval.end:
                break
        if cursor < interval.end:
            return False
    return True


def _accuraterip(
    plan: ExtractionPlan,
    candidate: CandidateAudio,
    provider: AccurateRipProvider | None,
    mode: FetchMode,
    cancel: CancellationToken,
) -> CheckedCandidate | None:
    if not plan.settings.use_accuraterip:
        return None
    snapshot = None
    if plan.accuraterip_file is None and provider is not None:
        snapshot = provider.lookup(disc_id(plan.layout), cancel, mode)
    verifier = AccurateRipVerifier(
        plan.layout, plan.accuraterip_file, enabled=True, snapshot=snapshot
    )
    checked: list[SampleRange] = []
    results: list[tuple[int, VerificationResult]] = []
    accumulators = {
        track.source.number: verifier.accumulator(
            track.source, track.audio.verification.frames
        )
        for track in plan.tracks
        if plan.verifies_track(track)
    }
    pressings = {
        track.source.number: verifier.pressing_accumulator(
            track.source, track.audio.verification.frames
        )
        for track in plan.tracks
        if plan.verifies_track(track)
    }
    for block in blocks(candidate.source, cancel):
        for track in plan.tracks:
            pressing = pressings.get(track.source.number)
            if pressing is not None:
                pressing.update(block.start, block.pcm, observed=block.observed)
            accumulator = accumulators.get(track.source.number)
            part = block.within(track.audio.verification)
            if accumulator is not None and part is not None:
                accumulator.update(part.pcm, observed=part.observed)
    for track in plan.tracks:
        accumulator = accumulators.get(track.source.number)
        if accumulator is None:
            continue
        digest = accumulator.digest()
        result = verifier.verify(
            track.source,
            digest,
            pressings=pressings.get(track.source.number),
            cancel=cancel,
        )
        results.append((track.source.number, result))
        window = digest.window.shifted(
            SampleFrameOffset(track.audio.verification.start)
        )
        if result.status == VerificationStatus.VERIFIED:
            checked.append(window)
        if result.pressings is not None:
            # A shifted checksum checks its shifted window, not the original
            # one. Boundary audio outside all matching windows stays unresolved.
            checked.extend(
                window.shifted(SampleFrameOffset(match.offset_frames))
                for match in result.pressings.matches
                if match.confidence > 0
            )
    if covers(tuple(checked), candidate.uncertain):
        return CheckedCandidate("AccurateRip", tuple(checked), tuple(results))
    return None


def check_candidate(
    plan: ExtractionPlan,
    original: JobResult,
    candidate: CandidateAudio,
    accuraterip: AccurateRipProvider | None,
    ctdb: CTDBProvider | None,
    mode: FetchMode,
    cancel: CancellationToken,
) -> CheckedCandidate:
    if not candidate.uncertain:
        return CheckedCandidate("Secure reading", ())
    failures: list[str] = []
    try:
        checked = _accuraterip(plan, candidate, accuraterip, mode, cancel)
        if checked is not None:
            return checked
    except (OSError, ValueError, TransportError) as error:
        failures.append(f"AccurateRip: {error}")
    if (
        not plan.complete_program
        or ctdb is None
        or not plan.settings.use_ctdb
        or not plan.settings.allow_ctdb_repair
    ):
        raise ValueError(
            "The databases did not confirm all uncertain audio. "
            "CTDB recovery requires the complete audio program and repair enabled. "
            + " ".join(failures)
        )
    disc = disc_geometry(plan.layout)
    if plan.ctdb_file is not None:
        with plan.ctdb_file.open("rb") as stream:
            database = parse_database(stream.read(MAX_DATABASE_BYTES + 1), disc)
    else:
        snapshot = ctdb.lookup(disc, cancel, mode)
        database = snapshot.database
        if database is None:
            raise ValueError(snapshot.detail)
    audio = CTDBAccumulator(disc)
    extent = SampleRange(
        SampleFramePosition(disc.start_sector * 588),
        SampleFramePosition((disc.start_sector + disc.sectors) * 588),
    )
    for block in blocks(candidate.source, cancel):
        part = block.within(extent)
        if part is not None:
            audio.update(part.start, part.pcm, observed=part.observed)
    context = RepairContext(
        plan=plan,
        original=original,
        source=candidate.source,
        audio=audio,
        database=database,
        file_hashes=(),
        erasures=candidate.erasures,
        uncertain=candidate.uncertain,
    )
    entries = sorted(
        (entry for entry in database.entries if entry.confidence > 0),
        key=lambda entry: (-entry.confidence, entry.identifier),
    )
    for entry in entries[:8]:
        cancel.check()
        try:
            proposal = assess_repair(context, entry.identifier, ctdb, mode, cancel)
            offset = proposal.repair.offset_frames
            window = SampleRange(
                SampleFramePosition(extent.start + STRIDE_FRAMES + offset),
                SampleFramePosition(extent.start + disc.window_end + offset),
            )
            if covers((window,), candidate.uncertain):
                return CheckedCandidate("CTDB", (window,), repair=proposal)
        except (OSError, ValueError, TransportError) as error:
            failures.append(f"CTDB reference {entry.identifier}: {error}")
    raise ValueError(
        "Database recovery could not confirm every uncertain sample. "
        "Audio outside a database checksum window must be resolved by reading. "
        + " ".join(failures)
    )
