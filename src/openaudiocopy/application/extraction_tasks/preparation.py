"""Fetch verification records before starting extraction."""

from dataclasses import dataclass

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.jobs.progress import ExtractionProgress
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.core.repair.ctdb.records import RecoveryRecord
from openaudiocopy.core.verification.accuraterip.disc import (
    disc_id,
    verification_unavailable_reason,
)
from openaudiocopy.core.verification.accuraterip.snapshot import (
    AccurateRipSnapshot,
    LookupStatus,
)
from openaudiocopy.core.verification.ctdb.disc import disc_geometry
from openaudiocopy.core.verification.ctdb.localization import (
    RecoveryLoader,
    RecoveryUnavailable,
)
from openaudiocopy.core.verification.ctdb.model import CTDBEntry, CTDBSnapshot
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import TransportError
from openaudiocopy.external.resources import FetchMode


def _recovery_loader(
    provider: CTDBProvider | None, mode: FetchMode
) -> RecoveryLoader | None:
    if provider is None:
        return None

    def load(entry: CTDBEntry, cancel: CancellationToken) -> RecoveryRecord:
        try:
            return provider.recovery(entry, cancel, mode)
        except TransportError as error:
            raise RecoveryUnavailable(str(error)) from error

    return load


@dataclass(frozen=True, slots=True)
class VerificationPreparation:
    accuraterip: AccurateRipSnapshot | None
    ctdb: CTDBSnapshot | None
    recovery: RecoveryLoader | None


def prepare_verification(
    plan: ExtractionPlan,
    cancel: CancellationToken,
    events: ExtractionProgress,
    provider: AccurateRipProvider | None,
    ctdb_provider: CTDBProvider | None,
    mode: FetchMode,
) -> VerificationPreparation:
    snapshot = None
    if (
        not cancel.cancelled
        and provider is not None
        and plan.settings.use_accuraterip
        and any(plan.verifies_track(t) for t in plan.tracks)
        and plan.accuraterip_file is None
        and verification_unavailable_reason(plan.layout) is None
    ):
        events.phase(JobPhase.PREPARING, "Looking up AccurateRip verification data")
        try:
            snapshot = provider.lookup(disc_id(plan.layout), cancel, mode)
        except JobCancelled:
            # The engine records cancellation using its ordinary job result.
            pass
        except ValueError as error:
            snapshot = AccurateRipSnapshot(None, LookupStatus.INVALID, str(error))
    ctdb = None
    if (
        not cancel.cancelled
        and ctdb_provider is not None
        and plan.settings.use_ctdb
        and plan.complete_program
        and plan.ctdb_file is None
    ):
        try:
            disc = disc_geometry(plan.layout)
            selected = tuple(t.source.number for t in plan.tracks)
            if selected == tuple(
                t.number for t in plan.layout.tracks if t.kind == TrackKind.AUDIO
            ):
                events.phase(
                    JobPhase.PREPARING, "Looking up CUETools DB verification data"
                )
                ctdb = ctdb_provider.lookup(disc, cancel, mode)
        except JobCancelled, ValueError:
            # The engine records cancellation and unsupported geometry itself.
            pass
    return VerificationPreparation(
        snapshot, ctdb, _recovery_loader(ctdb_provider, mode)
    )
