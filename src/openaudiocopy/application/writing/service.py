"""Prepare before taking ownership; preserve writing and verification outcomes."""

import json
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import AudioDrive, DeviceError, DeviceErrorCode
from openaudiocopy.core.writing.cd_text import check_cd_text_size
from openaudiocopy.core.writing.codes import validate_codes
from openaudiocopy.core.writing.devices import (
    CAPACITY_TEST_SECTORS,
    CapacityTest,
    MediaGenerationDrive,
    Progress,
    Recorder,
    RecorderFailure,
    WritableMedia,
    WriteCompletionAction,
    WriteOptions,
    WriteProgress,
    WriterBackend,
)
from openaudiocopy.core.writing.model import plan_disc
from openaudiocopy.core.writing.progress import (
    SINGLE_SPEED_KBPS,
    AverageSpeed,
    speed_note,
)
from openaudiocopy.persistence.documents import report_header

from .prepare import prepare_disc
from .project import OpenProject
from .verification import REREADS, WriteVerification, verify_written_disc


@dataclass(frozen=True, slots=True)
class WriteResult:
    status: str
    recorder: str
    written: bool = False
    simulated: bool = False
    verification: WriteVerification | None = None
    verification_status: str = "Not requested"
    error: str = ""
    warnings: tuple[str, ...] = ()
    report: Path | None = None
    completion_status: str = "Not requested"
    # Facts about the finished job that are not problems, such as silent samples
    # a write correction dropped or edge samples read-back could not compare.
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # A saved result returns its lists; keep the record's own tuple type.
        object.__setattr__(self, "warnings", tuple(self.warnings))
        object.__setattr__(self, "notes", tuple(self.notes))


@dataclass(frozen=True, slots=True)
class CopySourceRead:
    """What reading the source disc of a CD copy left for the write report."""

    read_problems: tuple[str, ...]
    warnings: tuple[str, ...]
    # The user chose to write the copy despite its read problems.
    read_problems_accepted: bool


def _samples(count: int) -> str:
    return f"{count} sample" if count == 1 else f"{count} samples"


def _reread_note(verified: WriteVerification) -> str:
    """What reading the differing passages again showed."""
    first = verified.comparison.mismatched_frames
    if verified.matched_on_reread:
        return (
            f"The first read differed in {_samples(first)}; read again, past the "
            "drive's cache, the disc matched."
        )
    if verified.still_differing_frames:
        return (
            f"{_samples(verified.still_differing_frames)} still differed after "
            f"reading the passage {REREADS} times."
        )
    return ""


def _uncompared_note(verified: WriteVerification) -> str:
    ends = []
    if verified.uncompared_leading_frames:
        ends.append(f"the first {verified.uncompared_leading_frames}")
    if verified.uncompared_trailing_frames:
        ends.append(f"the last {verified.uncompared_trailing_frames}")

    return (
        f"Read-back did not compare {' and '.join(ends)} samples of the disc: "
        "the sample corrections place them outside what was written or can be read."
    )


Reserve = Callable[[str, CancellationToken], AbstractContextManager[None]]
LoadDrive = Callable[[str, CancellationToken], AudioDrive]
FinishDisc = Callable[[str, str, WriteCompletionAction, CancellationToken], None]


class WritingService:
    def __init__(
        self,
        backend: WriterBackend,
        root: Path,
        load_drive: LoadDrive,
        reserve: Reserve = lambda *_: nullcontext(),
        reserve_all: Callable[
            [CancellationToken], AbstractContextManager[None]
        ] = lambda _: nullcontext(),
        *,
        finish_disc: FinishDisc | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.backend = backend
        self.root = root
        self.load_drive = load_drive
        self.reserve = reserve
        self.reserve_all = reserve_all
        self.finish_disc = finish_disc
        # Seconds, for the speed the recorder wrote at.
        self.clock = clock

    def discover(self, cancel: CancellationToken) -> tuple[Recorder, ...]:
        with self.reserve_all(cancel):
            return self.backend.discover(cancel)

    def inspect(self, recorder: Recorder, cancel: CancellationToken) -> WritableMedia:
        with self.reserve(recorder.identifier, cancel):
            return self.backend.inspect(recorder, cancel)

    def erase(
        self,
        media: WritableMedia,
        cancel: CancellationToken,
        progress: Progress,
        *,
        quick: bool,
    ) -> None:
        with self.reserve(media.recorder.identifier, cancel):
            self.backend.erase(media, cancel, progress, quick=quick)

    def test_capacity(
        self,
        media: WritableMedia,
        speed_kbps: int,
        cancel: CancellationToken,
        progress: Progress,
    ) -> CapacityTest:
        """EAC's Test CD-R Capacity: a simulated 95-minute write of silence."""
        with self.reserve(media.recorder.identifier, cancel):
            return self.backend.test_capacity(
                media, CAPACITY_TEST_SECTORS, speed_kbps, cancel, progress
            )

    def write(
        self,
        opened: OpenProject,
        media: WritableMedia,
        options: WriteOptions,
        cancel: CancellationToken,
        progress: Progress,
        *,
        read_correction: int = 0,
        copy_source: CopySourceRead | None = None,
    ) -> WriteResult:
        warnings: list[str] = []
        notes: list[str] = []
        generation: str | None = None
        result = WriteResult("Preparing", media.recorder.name)
        self.root.mkdir(parents=True, exist_ok=True)
        report = self.root / f"write-{uuid4().hex}.json"
        details: dict[str, object] = {
            **report_header("disc-write"),
            "started_at": datetime.now(UTC).isoformat(),
            "project": asdict(opened.project),
            "options": asdict(options),
            "media": asdict(media),
            "read_correction": read_correction,
            "verification_scope": (
                "Program-area PCM and TOC. Physical lead-in, lead-out, CD-Text "
                "and subchannel codes are not read back by this comparison."
            ),
        }
        if copy_source is not None:
            # Read-back compares the burn with the image only, so the faults
            # of the source read stay with the burn in its report.
            details["copy_source"] = asdict(copy_source)
        # Confirm report storage before issuing any irreversible recorder command.
        self._save(report, result, details)
        try:
            if options.codes:
                validate_codes(opened.project)
            # A disc left open takes the session after its last one.
            session = media.next_session(options.first_track)
            check_cd_text_size(plan_disc(opened.project, session), options)
            with prepare_disc(
                opened,
                cancel,
                progress,
                directory=self.root / "working",
                write_offset=options.write_offset,
                warning=warnings.append,
                session=session,
            ) as prepared:
                details["prepared_sha256"] = prepared.sha256
                details["written_sha256"] = prepared.written_sha256
                details["dropped_edge_frames"] = asdict(prepared.dropped)
                if prepared.dropped.audio_lost:
                    warnings.extend(prepared.dropped.messages())
                else:
                    notes.extend(prepared.dropped.messages())
                result = replace(result, status="Writing")
                # The report states what the correction drops before the burn.
                self._save(report, result, details)

                # The speed the recorder actually wrote at, which it may
                # choose for itself whatever speed was selected.
                speed = AverageSpeed(prepared.plan)

                def observed(value: WriteProgress) -> None:
                    speed.add(self.clock(), value)
                    progress(value)

                with self.reserve(media.recorder.identifier, cancel):
                    completed = self.backend.write(
                        media, prepared, options, cancel, observed
                    )
                    generation = completed.generation
                    details["written_generation"] = generation
                    details["recorder_diagnostics"] = list(completed.diagnostics)
                    warnings.extend(completed.warnings)
                if speed.speed is not None:
                    details["write_speed"] = {
                        "selected_kbps": options.speed_kbps,
                        "measured_kbps": round(speed.speed * SINGLE_SPEED_KBPS),
                    }
                    if note := speed_note(options.speed_kbps, speed.speed):
                        notes.append(note)
                result = replace(
                    result,
                    status="Simulation completed" if options.simulate else "Written",
                    written=not options.simulate,
                    simulated=options.simulate,
                )
                if options.verify and not options.simulate:
                    result = replace(result, verification_status="Pending")
                result = self._update_report(report, result, details)

                if options.verify and not options.simulate:
                    try:
                        cancel.check()
                        drive = self._readable_disc(
                            media.recorder.identifier, generation, cancel
                        )
                        verified = verify_written_disc(
                            prepared,
                            drive,
                            cancel,
                            progress,
                            read_correction=read_correction,
                            overread=options.overread,
                        )
                        status = "Matched" if verified.matched else "Mismatched"
                        if verified.missing_frames:
                            status = "Incomplete"
                        if verified.uncompared_frames:
                            notes.append(_uncompared_note(verified))
                        if note := _reread_note(verified):
                            notes.append(note)
                        result = replace(
                            result, verification=verified, verification_status=status
                        )
                    except JobCancelled:
                        result = replace(result, verification_status="Cancelled")
                    except Exception as error:
                        result = replace(
                            result, verification_status="Failed", error=str(error)
                        )
        except JobCancelled:
            result = replace(result, status="Cancelled")
        except Exception as error:
            if isinstance(error, RecorderFailure):
                details["recorder_diagnostics"] = list(error.diagnostics)
            result = replace(
                result,
                status="Written" if result.written else "Failed",
                error=str(error),
            )
        result = replace(
            result,
            warnings=(*result.warnings, *warnings),
            notes=tuple(notes),
            report=report,
        )
        result = self._finish_disc(result, media, generation, options, cancel)
        return self._update_report(report, result, details)

    def _finish_disc(
        self,
        result: WriteResult,
        media: WritableMedia,
        generation: str | None,
        options: WriteOptions,
        cancel: CancellationToken,
    ) -> WriteResult:
        if (
            not result.written
            or result.simulated
            or result.error
            or result.status != "Written"
            or cancel.cancelled
            or result.verification_status in ("Pending", "Failed", "Cancelled")
        ):
            return result
        if options.completion == WriteCompletionAction.LEAVE:
            return replace(result, completion_status="Left loaded")

        try:
            if generation is None:
                raise ValueError("The written disc's insertion could not be confirmed")
            if self.finish_disc is None:
                raise ValueError("Recorder tray control is unavailable")
            self.finish_disc(
                media.recorder.identifier, generation, options.completion, cancel
            )
        except JobCancelled:
            return replace(result, completion_status="Cancelled")
        except Exception as error:
            return replace(
                result,
                completion_status="Failed",
                warnings=(
                    *result.warnings,
                    f"Could not {options.completion.value} the written disc: {error}",
                ),
            )
        status = (
            "Ejected"
            if options.completion == WriteCompletionAction.EJECT
            else "Reloaded"
        )
        return replace(result, completion_status=status)

    def _update_report(
        self, path: Path, result: WriteResult, details: dict[str, object]
    ) -> WriteResult:
        # Report creation must succeed before burning. After the recorder runs,
        # a storage failure must not skip read-back or change its actual outcome.
        try:
            self._save(path, result, details)
        except OSError as error:
            warning = f"Could not update writing report: {error}"
            if warning not in result.warnings:
                result = replace(result, warnings=(*result.warnings, warning))
        return result

    def _readable_disc(
        self, identifier: str, generation: str | None, cancel: CancellationToken
    ) -> AudioDrive:
        if generation is None:
            raise ValueError("The written disc's insertion could not be confirmed")
        # The writer can finish before the OS has mounted the new audio session.
        # Retry readiness only; PCM/layout failures remain verification failures.
        for attempt in range(61):
            cancel.check()
            try:
                drive = self.load_drive(identifier, cancel)
                if not isinstance(drive, MediaGenerationDrive):
                    raise ValueError(
                        "The reader cannot confirm the written disc's insertion"
                    )
                if (
                    drive.info.identifier != identifier
                    or drive.insertion_generation != generation
                ):
                    raise DeviceError(
                        DeviceErrorCode.MEDIA_CHANGED,
                        "The written CD was removed or replaced before read-back",
                    )
                return drive
            except DeviceError as error:
                if attempt == 60 or error.code not in (
                    DeviceErrorCode.NO_MEDIA,
                    DeviceErrorCode.BUSY,
                    DeviceErrorCode.TIMEOUT,
                ):
                    raise
                cancel.wait(0.5)
        raise AssertionError("Disc readiness must return or raise")

    @staticmethod
    def _save(path: Path, result: WriteResult, details: dict[str, object]) -> None:
        payload = {**details, "result": asdict(result)}
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, default=str, indent=2), encoding="utf-8"
        )
        temporary.replace(path)
