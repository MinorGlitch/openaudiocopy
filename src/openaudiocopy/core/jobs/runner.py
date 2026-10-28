"""Coordinate one extraction plan without Qt, device-specific policy or DSP."""

import logging
import tempfile
import time
import wave
from collections.abc import Callable
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from threading import Lock

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import (
    AudioDrive,
    DeviceError,
    DeviceErrorCode,
)
from openaudiocopy.core.extraction.processing import ProcessingSink
from openaudiocopy.core.extraction.routing import FileRouter
from openaudiocopy.core.extraction.sequential import ReadPositionError, ShortReadError
from openaudiocopy.core.extraction.stream import PcmSink
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.models.recovery import (
    RECOVERY_ROUND,
    RecoveryPhase,
    RecoveryProgress,
)
from openaudiocopy.core.models.units import SampleFrameCount
from openaudiocopy.core.models.verification import NOT_VERIFIED
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.batches import OutputBatch, output_batches
from openaudiocopy.core.planning.output_paths import output_destinations
from openaudiocopy.core.planning.plan import ExtractionPlan, PlannedTrack
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.core.verification.accuraterip.snapshot import AccurateRipSnapshot
from openaudiocopy.core.verification.ctdb.localization import RecoveryLoader
from openaudiocopy.core.verification.ctdb.model import CTDBSnapshot
from openaudiocopy.core.verification.ctdb.service import CTDBVerifier
from openaudiocopy.encoding.batch import EncodingBatch
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.planning import extraction_encoding
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.outputs.audio import publish_wave
from openaudiocopy.outputs.cue import write_cue
from openaudiocopy.outputs.pcm import PcmSpool
from openaudiocopy.outputs.repair_audio import RepairCapture, begin_capture
from openaudiocopy.outputs.wave import OutputIntegrityError
from openaudiocopy.outputs.workspace import JobWorkspace

from .comparison import compare_passes
from .control import ExtractionControl, TrackSkipped
from .measurements import FileMeasurements
from .model import (
    EncodingOutcome,
    FilePassResult,
    JobFailure,
    JobPhase,
    JobProgress,
    JobResult,
    OutputFileResult,
    PassComparison,
    PassResult,
    PassStatus,
    RunDetails,
    TrackResult,
    TrackStatus,
)
from .reading import AcquisitionSession, DiscardAudio, read_pass

logger = logging.getLogger(__name__)
ProgressSink = Callable[[JobProgress], None]
ZERO_FRAMES = SampleFrameCount(0)


class ExtractionJob:
    """Single-use synchronous engine entry point; callers choose their worker."""

    def __init__(
        self,
        plan: ExtractionPlan,
        drive: AudioDrive,
        cancel: CancellationToken,
        progress: ProgressSink | None = None,
        *,
        accuraterip: AccurateRipSnapshot | None = None,
        ctdb: CTDBSnapshot | None = None,
        ctdb_recovery_loader: RecoveryLoader | None = None,
        encoding_queue: EncodingQueue | None = None,
        result_sink: Callable[[JobResult], None] | None = None,
        preparation_notices: tuple[str, ...] = (),
    ) -> None:
        self.plan = plan
        self.drive = drive
        self.cancel = cancel
        self._progress = progress
        self._result_sink = result_sink
        self._warnings: list[str] = list(preparation_notices)
        self._accuraterip = accuraterip
        self._ctdb = ctdb
        self._ctdb_recovery_loader = ctdb_recovery_loader
        self._ctdb_verifier: CTDBVerifier | None = None
        self._repair_capture: RepairCapture | None = None
        self._repair_audio: RepairAudio | None = None
        self._encoding_queue = encoding_queue
        self._owns_encoding_queue = encoding_queue is None
        self._encoding_batch: EncodingBatch | None = None

        self._results = [
            TrackResult(number=track.source.number, title=track.title)
            for track in plan.tracks
        ]
        self._file_passes = {
            (file.filename, kind): FilePassResult(file=file, kind=kind)
            for file in plan.output.files
            for kind in plan.operation.passes
        }
        self._workspace = JobWorkspace(plan)
        self._outputs: list[OutputFileResult] = []
        self._encoding_results: list[EncodingOutcome] = []
        self._started_at = ""
        self._finished_at = ""
        self._pass = ReadPass.COPY
        self._cue_sheets: list[Path] = []

        self._started = False
        self._lock = Lock()

        self._sequence = 0
        self._last_emit = 0.0
        self._last_phase: tuple[JobPhase, int | None] | None = None

        self._finished_work = 0
        self._work_done = 0
        self._current: int | None = None
        self._recovery_progress: RecoveryProgress | None = None
        self._read_done = ZERO_FRAMES
        self._file_read_done = 0

    def run(self, *, preparation_failure: JobFailure | None = None) -> JobResult:
        with self._lock:
            if self._started:
                raise RuntimeError("An extraction job can only run once")

            self._started = True

        self._started_at = datetime.now(UTC).isoformat()
        phase = JobPhase.COMPLETED
        failure: JobFailure | None = None
        self._emit(JobPhase.PREPARING, "Preparing extraction")

        try:
            self.cancel.check()
            if preparation_failure is not None:
                phase, failure = JobPhase.FAILED, preparation_failure
            else:
                self._extract_disc()
            if self._ctdb_verifier is not None and self._ctdb_recovery_loader:
                self._emit(JobPhase.FINALIZING, "Checking CUETools DB differences")
                self._ctdb_verifier.localize(self.cancel, self._ctdb_recovery_loader)
        except JobCancelled:
            phase = JobPhase.CANCELLED
            self._mark_current(TrackStatus.CANCELLED)
        except ReadPositionError as error:
            phase = JobPhase.FAILED
            failure = JobFailure("timing_problem", str(error))
            self._mark_current(TrackStatus.FAILED)
        except DeviceError as error:
            phase = JobPhase.FAILED
            failure = JobFailure(error.code.value, str(error))
            self._mark_current(TrackStatus.FAILED)
        except ShortReadError as error:
            phase = JobPhase.FAILED
            failure = JobFailure(
                "too_many_samples" if error.excess else "short_read", str(error)
            )
            self._mark_current(TrackStatus.FAILED)
        except OutputIntegrityError as error:
            phase = JobPhase.FAILED
            failure = JobFailure("output_integrity", str(error))
            self._mark_current(TrackStatus.FAILED)
        except EncoderError as error:
            phase = JobPhase.FAILED
            failure = JobFailure("encoder_unavailable", str(error))
            self._mark_current(TrackStatus.FAILED)
        except (OSError, wave.Error) as error:
            phase = JobPhase.FAILED
            failure = JobFailure("output_io", str(error))
            self._mark_current(TrackStatus.FAILED)
        except Exception as error:
            logger.exception("Unexpected extraction failure")
            phase = JobPhase.FAILED
            failure = JobFailure("internal_error", str(error))
            self._mark_current(TrackStatus.FAILED)

        if self._encoding_batch is not None:
            try:
                self._finish_encoding()
            except JobCancelled:
                phase = JobPhase.CANCELLED
                self._mark_current(TrackStatus.CANCELLED)
            except Exception as error:
                phase = JobPhase.FAILED
                failure = failure or JobFailure("encoding_failed", str(error))
                self._mark_current(TrackStatus.FAILED)
        try:
            self._finish_repair_capture(phase)
        except JobCancelled:
            phase = JobPhase.CANCELLED
            if self._repair_capture is not None:
                self._repair_capture.discard()
        except OSError as error:
            phase = JobPhase.FAILED
            failure = failure or JobFailure("repair_audio_io", str(error))
            if self._repair_capture is not None:
                try:
                    self._repair_capture.discard()
                except OSError as cleanup_error:
                    self._warnings.append(
                        f"Repair audio cleanup failed: {cleanup_error}"
                    )
        self._finished_at = datetime.now(UTC).isoformat()
        try:
            result = self._finalize_result(phase, failure)
        finally:
            if self._owns_encoding_queue and self._encoding_queue is not None:
                self._encoding_queue.close()
        message = result.failure.message if result.failure else result.phase.value
        self._emit(result.phase, message)
        return result

    def _extract_disc(self) -> None:
        if self.plan.encodings:
            if self._encoding_queue is None:
                self._encoding_queue = EncodingQueue(self.plan.encoding_workers)
            self._encoding_batch = EncodingBatch(
                extraction_encoding(self.plan), self._encoding_queue, self.cancel
            )
        self.cancel.check()
        if self.drive.info != self.plan.drive:
            raise DeviceError(
                DeviceErrorCode.MEDIA_CHANGED, "Drive differs from the plan"
            )

        with self.drive.open(self.plan.layout.media_id, cancel=self.cancel) as session:
            if session.layout != self.plan.layout:
                raise DeviceError(
                    DeviceErrorCode.MEDIA_CHANGED, "Disc layout has changed"
                )

            verifier = AccurateRipVerifier(
                self.plan.layout,
                self.plan.accuraterip_file,
                enabled=self.plan.settings.use_accuraterip,
                snapshot=self._accuraterip,
            )
            self._ctdb_verifier = CTDBVerifier(
                self.plan.layout,
                tuple(track.source.number for track in self.plan.tracks),
                self.plan.operation.passes,
                enabled=self.plan.settings.use_ctdb,
                complete_selection=self.plan.complete_program,
                snapshot=self._ctdb,
                path=self.plan.ctdb_file,
            )
            self.cancel.check()
            self._workspace.create()
            self._repair_capture = begin_capture(self.plan, self._workspace.directory)

            acquisitions = AcquisitionSession(session)
            for batch in output_batches(self.plan.output):
                for kind in self.plan.operation.passes:
                    self.cancel.check()
                    self._pass = kind
                    try:
                        self._run_batch(acquisitions, batch, verifier)
                    except TrackSkipped:
                        self._skip_pass(batch.files[0], kind)
                    self._workspace.record(self._result(self._read_phase, None))

            self._current = None
            self._emit(JobPhase.FINALIZING, "Finalizing results")
            self.cancel.check()
            if self.plan.operation.writes_audio:
                self._publish_remaining_cues()

    def _finish_repair_capture(self, phase: JobPhase) -> None:
        if self._repair_capture is None:
            return
        assert self._ctdb_verifier is not None
        if phase != JobPhase.COMPLETED or not self._ctdb_verifier.can_assess_repair(
            ReadPass.COPY, self.cancel
        ):
            self._repair_capture.discard()
            return

        self._repair_audio = self._repair_capture.finish(self.cancel)
        if self._repair_audio is None:
            self._warnings.append(
                "CTDB repair is unavailable because repeated source samples differed."
            )

    def _finalize_result(
        self, phase: JobPhase, failure: JobFailure | None
    ) -> JobResult:
        try:
            if self._encoding_batch is not None:
                self._encoding_batch.cleanup_unsubmitted()
            self._workspace.cleanup()
        except OSError as error:
            phase = JobPhase.FAILED
            failure = JobFailure("cleanup_failed", str(error))

        result = self._result(phase, failure)
        if self._result_sink is not None:
            try:
                self._result_sink(result)
            except Exception as error:
                self._warnings.append(f"Could not save checksum history: {error}")
                result = self._result(phase, failure)

        if self._workspace.created:
            try:
                self._workspace.record(result)
            except OSError as error:
                result = self._result(
                    JobPhase.FAILED, JobFailure("manifest_failed", str(error))
                )

        if self._workspace.created and self.plan.write_report:
            try:
                self._workspace.write_log(result)
            except OSError as error:
                result = replace(
                    result,
                    phase=JobPhase.FAILED,
                    failure=result.failure or JobFailure("log_failed", str(error)),
                    log_path=None,
                    warnings=(
                        *result.warnings,
                        f"Could not save extraction log: {error}",
                    ),
                )
                try:
                    self._workspace.record(result)
                except OSError:
                    logger.exception("Could not record log failure")

        return result

    @property
    def _read_phase(self) -> JobPhase:
        return JobPhase.TESTING if self._pass == ReadPass.TEST else JobPhase.READING

    def _spool_path(self, file: AudioFile) -> Path:
        if self._encoding_batch is not None:
            self._encoding_batch.artifacts.mkdir(exist_ok=True)
            return self._encoding_batch.reserve(
                self._encoding_batch.artifacts / (file.filename + ".pcm")
            )
        return self._workspace.staging / (file.filename + ".pcm")

    def _run_batch(
        self,
        session: AcquisitionSession,
        batch: OutputBatch,
        verifier: AccurateRipVerifier,
    ) -> None:
        # File grouping keeps one source pass per track, even when that pass
        # feeds several index files. No synthetic tracks or repeated CRC passes.
        with ExitStack() as streams:
            targets: dict[str, ProcessingSink] = {}
            for file in batch.files:
                if self._pass == ReadPass.TEST:
                    sink = DiscardAudio()
                else:
                    target = streams.enter_context(self._spool_path(file).open("wb"))
                    sink = PcmSpool(target)
                scratch = (
                    streams.enter_context(
                        tempfile.TemporaryFile(dir=self._workspace.staging)
                    )
                    if file.processing.deferred
                    else None
                )
                targets[file.filename] = ProcessingSink(
                    file, sink, self.cancel, scratch=scratch
                )
            self._read_batch(session, batch, targets, verifier)

        self._finished_work += self._file_read_done
        self._file_read_done = 0
        if self._pass == ReadPass.COPY:
            for file in batch.files:
                self.cancel.check()
                self._publish_file(
                    file, targets[file.filename].digest(), targets[file.filename].result
                )
        self._current = None

    def _read_batch(
        self,
        session: AcquisitionSession,
        batch: OutputBatch,
        targets: dict[str, ProcessingSink],
        verifier: AccurateRipVerifier,
    ) -> None:
        self._file_read_done = 0
        measurements = FileMeasurements(
            batch.files, self.plan.settings.read_offset_frames
        )
        status = PassStatus.READING
        for file in batch.files:
            key = file.filename, self._pass
            self._file_passes[key] = FilePassResult(
                file=file, kind=self._pass, status=status
            )
        try:
            for number in batch.tracks:
                track = next(t for t in self.plan.tracks if t.source.number == number)
                self._current = self.plan.tracks.index(track)
                self.cancel.check()
                scope = (
                    self.cancel.track_pass(number, self._pass)
                    if isinstance(self.cancel, ExtractionControl)
                    and self.plan.output_mode in (OutputMode.TRACKS, OutputMode.CATALOG)
                    else nullcontext()
                )
                router = FileRouter(number, track.audio.output, batch.files, targets)
                with scope:
                    self._read_track(session, track, router, verifier, measurements)
                self._emit_read_result(track)
                self._file_read_done += self.plan.read_range(track).frames

            for file in batch.files:
                track = next(
                    t
                    for t in self.plan.tracks
                    if t.source.number == file.spans[0].track_number
                )
                started = time.monotonic()
                try:
                    targets[file.filename].finish(
                        lambda done, file=file, track=track: self._file_progress(
                            JobPhase.PROCESSING
                            if file.processing.normalization.enabled
                            else JobPhase.TRIMMING,
                            file,
                            done,
                            track,
                        )
                    )
                finally:
                    measurements.processing(file.filename, time.monotonic() - started)
                if file.processing.deferred:
                    self._file_read_done += file.frames
                rendered = targets[file.filename].result
                if (
                    rendered is None
                    or targets[file.filename].digest().frames != rendered.trim.frames
                ):
                    raise OutputIntegrityError("Read differs from the output layout")
            status = PassStatus.COMPLETE
        except TrackSkipped:
            status = PassStatus.SKIPPED
            raise
        except JobCancelled:
            status = PassStatus.CANCELLED
            raise
        except Exception:
            status = PassStatus.FAILED
            raise
        finally:
            for file in batch.files:
                self._file_passes[file.filename, self._pass] = FilePassResult(
                    file=file,
                    kind=self._pass,
                    status=status,
                    digest=targets[file.filename].digest()
                    if status == PassStatus.COMPLETE
                    else None,
                    processing=targets[file.filename].result
                    if status == PassStatus.COMPLETE
                    else None,
                    source_digest=targets[file.filename].source_digest()
                    if status == PassStatus.COMPLETE
                    else None,
                    measurements=measurements.result(file.filename),
                )

    def _skip_pass(self, file: AudioFile, kind: ReadPass) -> None:
        # Skip is only exposed for a single-track file. No partial audio is published.
        assert len(file.spans) == 1 and self._current is not None
        track = self.plan.tracks[self._current]
        previous = self._results[self._current]
        read = previous.pass_result(kind)
        if read is not None:
            self._record_pass(
                replace(
                    read,
                    status=PassStatus.SKIPPED,
                    digest=None,
                    checksums=(),
                    accuraterip=NOT_VERIFIED,
                )
            )
        self._mark_current(TrackStatus.SKIPPED)
        self._emit_read_result(track)
        self._warnings.append(
            f"{kind.value} of track {track.source.number:02d} skipped"
        )
        if self._ctdb_verifier is not None:
            self._ctdb_verifier.skip_pass(kind)
        work = self.plan.read_range(track).frames
        if file.processing.deferred:
            work += file.frames
        if kind == ReadPass.COPY:
            if not self.plan.encodings or self.plan.keep_wave:
                work += 2 * file.frames
            spool = (
                self._encoding_batch.artifacts / (file.filename + ".pcm")
                if self._encoding_batch is not None
                else self._workspace.staging / (file.filename + ".pcm")
            )
            spool.unlink(missing_ok=True)
        self._finished_work += work
        self._work_done = self._finished_work
        self._file_read_done = 0
        self._current = None

    def _publish_file(
        self, file: AudioFile, expected: PcmDigest, processing: ProcessingResult | None
    ) -> None:
        tracks = tuple(
            next(t for t in self.plan.tracks if t.source.number == span.track_number)
            for span in file.spans
        )
        spool = self._spool_path(file)
        if self._encoding_batch is not None and not self.plan.keep_wave:
            self._encoding_batch.submit(
                file, spool, expected, self.cancel, processing=processing
            )
            return

        companions = tuple(
            cue
            for cue in self.plan.output.cue_sheets
            if self.plan.output_mode == OutputMode.IMAGE
            and cue.audio_filenames == (file.filename,)
        )
        published, cues = publish_wave(
            file=file,
            source=spool,
            digest=expected,
            staging=self._workspace.staging,
            directory=self._workspace.directory,
            companions=companions,
            cancel=self.cancel,
            write_progress=lambda done: self._file_progress(
                JobPhase.WRITING, file, done, tracks[0], rendered_frames=expected.frames
            ),
            check_progress=lambda done: self._file_progress(
                JobPhase.CHECKING,
                file,
                done,
                tracks[0],
                rendered_frames=expected.frames,
            ),
        )
        self._cue_sheets.extend(cues)
        self._outputs.append(replace(published, processing=processing))
        self._refresh_output_status()
        self._finished_work += 2 * file.frames
        if self._encoding_batch is not None:
            self._encoding_batch.submit(
                file, spool, expected, self.cancel, processing=processing
            )

    def _refresh_output_status(self) -> None:
        for index, track in enumerate(self.plan.tracks):
            files = self.plan.output.files_for(track.source.number)
            destinations = tuple(
                path
                for file in files
                for path in output_destinations(
                    self._workspace.directory,
                    file.filename,
                    self.plan.output_mode,
                    self.plan.encodings,
                    keep_wave=self.plan.keep_wave,
                )
            )
            written = {item.path: item for item in self._outputs if item.checked}
            if not destinations or any(path not in written for path in destinations):
                continue
            output = written[destinations[0]] if len(files) == 1 else None
            span = next(
                s for s in files[0].spans if s.track_number == track.source.number
            )
            self._results[index] = replace(
                self._results[index],
                status=TrackStatus.WRITTEN,
                output=output.path if output is not None else None,
                output_checked=True,
                file_range=(
                    output.processing.trim.map_range(span.file_range)
                    if output.processing is not None
                    else span.file_range
                )
                if output is not None
                else None,
            )

    def _publish_remaining_cues(self) -> None:
        if self._encoding_batch is not None and not self.plan.keep_wave:
            return
        already = {path.name for path in self._cue_sheets}
        pending = []
        for cue in self.plan.output.cue_sheets:
            if cue.filename in already:
                continue
            published = {output.path.name for output in self._outputs}
            if not set(cue.audio_filenames).issubset(published):
                self._warnings.append(
                    f"CUE sheet {cue.filename} was not saved "
                    "because audio files are missing"
                )
                continue
            staged = self._workspace.staging / cue.filename
            write_cue(cue, staged, self.cancel)
            pending.append((staged, cue.filename))
        self._cue_sheets.extend(
            self._workspace.publish_group(tuple(pending), self.cancel)
        )

    def _finish_encoding(self) -> None:
        assert self._encoding_batch is not None
        self._emit(JobPhase.ENCODING, "Waiting for encoded output validation")
        snapshots, cues = self._encoding_batch.finish(self.cancel)
        self._cue_sheets.extend(cues)
        failures = []
        for item in snapshots:
            request = item.request
            self._encoding_results.append(
                EncodingOutcome(
                    path=request.destination,
                    preset=request.preset.name,
                    codec=request.preset.codec,
                    status=item.status.value,
                    error=item.error,
                    version=request.identity.version,
                    executable_sha256=request.identity.sha256,
                    attempts=item.attempts,
                    validation=item.validation,
                )
            )
            if item.error:
                failures.append(item.error)
            if item.status != EncodingStatus.COMPLETE:
                failures.append(item.error or item.status.value)
                continue
            self._outputs.append(
                OutputFileResult(
                    path=request.destination,
                    source_filename=request.source_filename,
                    digest=request.artifact.digest,
                    processing=request.artifact.processing,
                    track_numbers=request.track_numbers,
                    preset=request.preset.identifier,
                    encoder_version=request.identity.version,
                    encoder_sha256=request.identity.sha256,
                    validation=item.validation,
                )
            )
            self._refresh_output_status()
        self.cancel.check()
        if failures:
            raise EncoderError("; ".join(dict.fromkeys(failures)))

    def _read_track(
        self,
        session: AcquisitionSession,
        track: PlannedTrack,
        output: PcmSink,
        verifier: AccurateRipVerifier,
        measurements: FileMeasurements,
    ) -> None:
        self._recovery_progress = None
        read_pass(
            session,
            self.plan,
            track,
            self._pass,
            output,
            verifier,
            self.cancel,
            lambda done: self._reading_progress(track, done),
            lambda event: self._secure_progress(track, event),
            self._record_pass,
            self._observe_canonical,
            self._repair_capture.write
            if self._repair_capture is not None and self._pass == ReadPass.COPY
            else None,
            timing=lambda source, seconds: measurements.reading(
                track.source.number, source, seconds
            ),
            effort=lambda work: measurements.effort(track.source.number, work),
        )
        if self._ctdb_verifier is not None:
            self._ctdb_verifier.finish(self.cancel)

    def _observe_canonical(self, start: int, pcm: bytes, observed: bool) -> None:
        if self._ctdb_verifier is not None:
            self._ctdb_verifier.update(self._pass, start, pcm, observed)

    def _record_pass(self, result: PassResult) -> None:
        assert self._current is not None
        previous = self._results[self._current]
        passes = tuple(p for p in previous.passes if p.kind != result.kind) + (result,)
        status = previous.status
        if result.status == PassStatus.COMPLETE:
            status = (
                TrackStatus.TESTED
                if result.kind == ReadPass.TEST
                else TrackStatus.EXTRACTED
            )
        updated = replace(previous, status=status, passes=passes)
        self._results[self._current] = replace(
            updated, comparison=compare_passes(updated)
        )

    def _emit_read_result(self, track: PlannedTrack) -> None:
        assert self._current is not None
        result = self._results[self._current]
        read = result.pass_result(self._pass)
        assert read is not None
        self._emit(
            self._read_phase,
            f"{self._pass.value} of track {track.source.number:02d}: "
            f"{read.status.value.lower()}",
            track,
            self._read_done,
            track_result=result,
        )

    def _secure_progress(self, track: PlannedTrack, event: RecoveryProgress) -> None:
        previous = self._recovery_progress
        previous_phase = previous.phase if previous else RecoveryPhase.CHECKING
        # A fast recovery must still reach observers and explicitly clear again.
        transition = event.phase != previous_phase
        round_finished = (
            event.phase != RecoveryPhase.CHECKING
            and event.attempt % RECOVERY_ROUND == 0
        )
        self._recovery_progress = event
        self._emit(
            self._read_phase,
            f"Secure {self._pass.value.lower()}: track {track.source.number:02d}",
            track,
            self._read_done,
            force=transition or round_finished,
        )

    def _reading_progress(self, track: PlannedTrack, done: SampleFrameCount) -> None:
        self._read_done = done
        self._work_done = self._finished_work + self._file_read_done + done
        self._emit(
            self._read_phase,
            f"{self._read_phase.value}: track {track.source.number:02d}",
            track,
            done,
        )

    def _file_progress(
        self,
        phase: JobPhase,
        file: AudioFile,
        done: SampleFrameCount,
        track: PlannedTrack,
        *,
        rendered_frames: SampleFrameCount | None = None,
    ) -> None:
        actual = file.frames if rendered_frames is None else rendered_frames
        prior = file.frames if phase == JobPhase.CHECKING else 0
        work = file.frames if done == actual else done
        self._work_done = self._finished_work + self._file_read_done + prior + work
        self._emit(
            phase,
            f"{phase.value}: {file.filename}",
            track,
            done,
            total=actual,
            filename=file.filename,
        )

    def _emit(
        self,
        phase: JobPhase,
        message: str,
        track: PlannedTrack | None = None,
        done: SampleFrameCount = ZERO_FRAMES,
        *,
        total: SampleFrameCount | None = None,
        track_result: TrackResult | None = None,
        filename: str | None = None,
        force: bool = False,
    ) -> None:
        now = time.monotonic()
        number = track.source.number if track else None
        if total is None:
            if track is None:
                total = ZERO_FRAMES
            elif phase in (JobPhase.READING, JobPhase.TESTING):
                total = self.plan.read_range(track).frames
            else:
                total = track.frames

        key = phase, number
        if (
            not force
            and track_result is None
            and key == self._last_phase
            and done != total
            and now - self._last_emit < 0.05
        ):
            return

        self._last_phase, self._last_emit = key, now
        self._sequence += 1
        event = JobProgress(
            job_id=self.plan.job_id,
            sequence=self._sequence,
            phase=phase,
            track_number=number,
            track_done=done,
            track_total=total,
            work_done=self._work_done,
            work_total=self.plan.total_work,
            message=message,
            recovery=self._recovery_progress
            if phase in (JobPhase.READING, JobPhase.TESTING)
            else None,
            track_result=track_result,
            filename=filename,
        )

        if self._progress is not None:
            try:
                self._progress(event)
            except Exception:
                logger.exception("Progress observer failed")

    def _mark_current(self, status: TrackStatus) -> None:
        for index, previous in enumerate(self._results):
            if previous.status == TrackStatus.EXTRACTED or (
                index == self._current and previous.status != TrackStatus.WRITTEN
            ):
                self._results[index] = replace(previous, status=status)

    def _result(self, phase: JobPhase, failure: JobFailure | None) -> JobResult:
        return JobResult(
            job_id=self.plan.job_id,
            phase=phase,
            virtual_source=self.plan.drive.virtual,
            tracks=tuple(self._results),
            directory=self._workspace.directory if self._workspace.created else None,
            failure=failure,
            offset_description=self.plan.settings.offset_description,
            outputs=tuple(self._outputs),
            cue_sheets=tuple(self._cue_sheets),
            warnings=self.plan.output.warnings
            + self.plan.processing_warnings
            + tuple(self._warnings)
            + tuple(
                f"Track {track.number:02d} Test & Copy: {track.comparison.value}"
                for track in self._results
                if self.plan.operation == ExtractionOperation.TEST_COPY
                and track.comparison != PassComparison.MATCH
            ),
            operation=self.plan.operation,
            details=RunDetails(
                version=version("openaudiocopy"),
                started_at=self._started_at,
                finished_at=self._finished_at,
                drive=self.plan.drive,
                layout=self.plan.layout,
                settings=self.plan.settings,
                album=self.plan.album,
                output_mode=self.plan.output_mode,
                presets=self.plan.encodings,
                catalog=self.plan.catalog,
                normalization=self.plan.normalization,
                trim_silence=self.plan.effective_trim,
                keep_wave=self.plan.keep_wave,
                report_checksum=self.plan.report_checksum,
                private_report_paths=self.plan.private_report_paths,
                report_frames=self.plan.report_frames,
                eac_log_compatibility=self.plan.eac_log_compatibility,
                encoder_configurations=self._encoding_batch.configurations
                if self._encoding_batch is not None
                else (),
            ),
            log_path=self._workspace.log_path
            if self._workspace.created and self.plan.write_report
            else None,
            encodings=tuple(self._encoding_results),
            ctdb=self._ctdb_verifier.results() if self._ctdb_verifier else (),
            repair_audio=self._repair_audio,
            file_passes=tuple(self._file_passes.values()),
            encoding_tasks=self._encoding_batch.identifiers
            if self._encoding_batch
            else (),
            retained_audio=tuple(self._encoding_batch.artifacts.glob("*.pcm"))
            if self._encoding_batch
            else (),
        )
