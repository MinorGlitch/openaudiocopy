"""Prepare optional external evidence before entering the extraction engine."""

from collections.abc import Callable

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import AudioDrive, DeviceError
from openaudiocopy.core.jobs.model import JobFailure, JobPhase, JobProgress, JobResult
from openaudiocopy.core.jobs.runner import ExtractionJob, ProgressSink
from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SampleFrameCount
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
from openaudiocopy.core.verification.ctdb.model import CTDBEntry
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import TransportError
from openaudiocopy.external.resources import FetchMode

from .disc_codes import prepare_disc_codes
from .extraction_records import ExtractionRecords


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


def extract(
    plan: ExtractionPlan,
    drive: AudioDrive,
    cancel: CancellationToken,
    progress: ProgressSink,
    provider: AccurateRipProvider | None,
    mode: FetchMode,
    encoding_queue: EncodingQueue | None = None,
    records: ExtractionRecords | None = None,
    ctdb_provider: CTDBProvider | None = None,
    *,
    prepared: Callable[[ExtractionPlan], None] | None = None,
) -> JobResult:
    preparation_failure = None
    notices: tuple[str, ...] = ()
    try:
        if plan.output.cue_sheets and plan.cue_metadata.read_codes:
            progress(
                JobProgress(
                    plan.job_id,
                    0,
                    JobPhase.PREPARING,
                    None,
                    SampleFrameCount(0),
                    SampleFrameCount(0),
                    0,
                    plan.total_work,
                    "Reading disc catalog number and track ISRCs",
                )
            )
            preparation = prepare_disc_codes(plan, drive, cancel)
            plan, notices = preparation.plan, preparation.notices
    except JobCancelled:
        pass  # The engine records a cancelled job without starting audio reads.
    except DeviceError as error:
        preparation_failure = JobFailure(error.code.value, str(error))
    except (OSError, ValueError) as error:
        preparation_failure = JobFailure("disc_metadata", str(error))
    if prepared is not None:
        prepared(plan)

    snapshot = None
    if (
        preparation_failure is None
        and not cancel.cancelled
        and provider is not None
        and plan.settings.use_accuraterip
        and any(plan.verifies_track(t) for t in plan.tracks)
        and plan.accuraterip_file is None
        and verification_unavailable_reason(plan.layout) is None
    ):
        progress(
            JobProgress(
                plan.job_id,
                0,
                JobPhase.PREPARING,
                None,
                SampleFrameCount(0),
                SampleFrameCount(0),
                0,
                plan.total_work,
                "Looking up AccurateRip verification data",
            )
        )
        try:
            snapshot = provider.lookup(disc_id(plan.layout), cancel, mode)
        except JobCancelled:
            # The engine records cancellation using its ordinary result contract.
            pass
        except ValueError as error:
            snapshot = AccurateRipSnapshot(None, LookupStatus.INVALID, str(error))
    ctdb = None
    if (
        preparation_failure is None
        and not cancel.cancelled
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
                progress(
                    JobProgress(
                        plan.job_id,
                        0,
                        JobPhase.PREPARING,
                        None,
                        SampleFrameCount(0),
                        SampleFrameCount(0),
                        0,
                        plan.total_work,
                        "Looking up CUETools DB verification data",
                    )
                )
                ctdb = ctdb_provider.lookup(disc, cancel, mode)
        except JobCancelled, ValueError:
            # The engine records cancellation and unsupported geometry itself.
            pass
    return ExtractionJob(
        plan,
        drive,
        cancel,
        progress,
        accuraterip=snapshot,
        ctdb=ctdb,
        ctdb_recovery_loader=_recovery_loader(ctdb_provider, mode),
        encoding_queue=encoding_queue,
        result_sink=records.save if records else None,
        preparation_notices=notices,
    ).run(preparation_failure=preparation_failure)
