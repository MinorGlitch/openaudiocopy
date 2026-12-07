"""Coordinate one extraction plan without Qt, device-specific policy or DSP."""

import logging
import tempfile
import time
import wave
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from openaudiocopy.core.control import CancellationToken, JobCancelled, ReadClock
from openaudiocopy.core.devices import (
    AudioDrive,
    DeviceError,
    DeviceErrorCode,
    EjectSession,
)
from openaudiocopy.core.extraction.block_digests import (
    BlockDigests,
    differing_ranges,
)
from openaudiocopy.core.extraction.drive_control import DriveControl
from openaudiocopy.core.extraction.processing import ProcessingSink
from openaudiocopy.core.extraction.routing import FileRouter
from openaudiocopy.core.extraction.sequential import ReadPositionError, ShortReadError
from openaudiocopy.core.extraction.stream import PcmSink
from openaudiocopy.core.extraction.tray import ExtractionTray
from openaudiocopy.core.models.drive_speed import DriveControlReport
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.output import AudioFile, OutputMode
from openaudiocopy.core.models.processing import ProcessingResult
from openaudiocopy.core.models.units import (
    FRAMES_PER_SECTOR,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.models.verification import NOT_VERIFIED
from openaudiocopy.core.pcm.checksums import PcmDigest
from openaudiocopy.core.planning.batches import OutputBatch, output_batches
from openaudiocopy.core.planning.plan import ExtractionPlan, PlannedTrack
from openaudiocopy.core.release import installed_version
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.core.verification.accuraterip.service import AccurateRipVerifier
from openaudiocopy.core.verification.accuraterip.snapshot import AccurateRipSnapshot
from openaudiocopy.core.verification.ctdb.localization import RecoveryLoader
from openaudiocopy.core.verification.ctdb.model import CTDBSnapshot
from openaudiocopy.core.verification.ctdb.service import CTDBVerifier
from openaudiocopy.core.verification.ctdb.submission import (
    CTDBSubmitter,
    SubmissionRequest,
    SubmissionResult,
    SubmissionState,
    submission_quality,
)
from openaudiocopy.encoding.batch import EncodingBatch
from openaudiocopy.encoding.planning import extraction_encoding
from openaudiocopy.encoding.process import EncoderError
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.images import inspect_image
from openaudiocopy.outputs.audio import publish_wave
from openaudiocopy.outputs.cue import write_cue
from openaudiocopy.outputs.extraction_playlists import publish_wave_playlist
from openaudiocopy.outputs.pcm import PcmSpool
from openaudiocopy.outputs.publication import publish_files
from openaudiocopy.outputs.repair_audio import RepairCapture, begin_capture
from openaudiocopy.outputs.wave import OutputIntegrityError
from openaudiocopy.outputs.workspace import JobWorkspace

from .comparison import compare_passes, comparison_warning
from .control import (
    ExtractionControl,
    TrackReadAborted,
    TrackReadFailed,
    TrackSkipped,
)
from .measurements import FileMeasurements
from .model import (
    EncodingOutcome,
    FilePassResult,
    JobFailure,
    JobPhase,
    JobResult,
    OutputError,
    OutputFileResult,
    PassComparison,
    PassResult,
    PassStatus,
    PresetLog,
    RunDetails,
    TrackResult,
    TrackStatus,
)
from .outputs import encoded_outputs, output_tracks
from .progress import ExtractionProgress
from .read_notices import assumed_gap_notices, skipped_turn_notices
from .reading import AcquisitionSession, DiscardAudio, read_pass
from .scheduling import ReadingSchedule

logger = logging.getLogger(__name__)


class ExtractionJob:
    """Single-use synchronous engine entry point; callers choose their worker."""

    def __init__(
        self,
        plan: ExtractionPlan,
        drive: AudioDrive,
        cancel: CancellationToken,
        events: ExtractionProgress | None = None,
        *,
        accuraterip: AccurateRipSnapshot | None = None,
        ctdb: CTDBSnapshot | None = None,
        ctdb_recovery_loader: RecoveryLoader | None = None,
        ctdb_submitter: CTDBSubmitter | None = None,
        encoding_queue: EncodingQueue | None = None,
        preparation_notices: tuple[str, ...] = (),
        read_clock: ReadClock | None = None,
    ) -> None:
        self.plan = plan
        self.drive = drive
        self.cancel = cancel
        self._events = events if events is not None else ExtractionProgress(plan)
        self._reading_schedule = ReadingSchedule(
            plan.settings.policy,
            lambda message: self._events.phase(self._read_phase, message),
            clock=read_clock,
        )
        self._warnings: list[str] = list(preparation_notices)
        self._accuraterip = accuraterip
        self._ctdb = ctdb
        self._ctdb_recovery_loader = ctdb_recovery_loader
        self._ctdb_submitter = ctdb_submitter
        self._ctdb_submission: SubmissionResult | None = None
        self._drive_control: DriveControl | None = None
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
        # Each track's Test digests, kept until its Copy compares with them.
        self._test_blocks: dict[int, dict[SampleRange, bytes]] = {}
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
        self._playlists: list[Path] = []
        self._cover_images: list[Path] = []
        self._output_errors: list[OutputError] = []

        self._started = False
        self._lock = Lock()

        self._current: int | None = None

    def run(self, *, preparation_failure: JobFailure | None = None) -> JobResult:
        with self._lock:
            if self._started:
                raise RuntimeError("An extraction job can only run once")

            self._started = True

        self._started_at = datetime.now(UTC).isoformat()
        phase = JobPhase.COMPLETED
        failure: JobFailure | None = None
        self._events.phase(JobPhase.PREPARING, "Preparing extraction")

        try:
            self.cancel.check()
            if preparation_failure is not None:
                phase, failure = JobPhase.FAILED, preparation_failure
            else:
                self._extract_disc()
            if self._ctdb_verifier is not None and self._ctdb_recovery_loader:
                self._events.phase(
                    JobPhase.FINALIZING, "Checking CUETools DB differences"
                )
                self._ctdb_verifier.localize(self.cancel, self._ctdb_recovery_loader)
            if self._ctdb_verifier is not None and self._ctdb_submitter is not None:
                self._submit_to_ctdb(self._ctdb_verifier, self._ctdb_submitter)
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
        return result

    def _submit_to_ctdb(self, verifier: CTDBVerifier, submit: CTDBSubmitter) -> None:
        """Offer the Copy pass to CTDB, as EAC's CTDB plugin does after a rip.

        Like the plugin, nothing is offered unless the Copy read every audio
        sample of the disc in order, and a Test pass, when there was one, did
        too. A failed submission never fails the rip.
        """
        planned = verifier.submissions(ReadPass.COPY, self.cancel)
        test_matches = None
        if ReadPass.TEST in self.plan.operation.passes:
            test_matches = verifier.passes_agree(ReadPass.TEST, ReadPass.COPY)
            if test_matches is None:
                return
        if not planned:
            return

        copy = next(r for r in verifier.results() if r.kind == ReadPass.COPY)
        suspicious = sum(
            len(result.recovery.suspicious_ranges)
            for track in self._results
            if (result := track.pass_result(ReadPass.COPY)) is not None
        )
        request = SubmissionRequest(
            disc_id=copy.disc_id or "",
            planned=planned,
            newest_entry=verifier.newest_entry,
            confidence=self._worst_accuraterip_confidence() + 1,
            quality=submission_quality(
                test_matches=test_matches,
                secure=self.plan.settings.read_mode.secure,
                suspicious=suspicious,
                sectors=verifier.sectors,
            ),
            artist=self.plan.album.performer,
            title=self.plan.album.title,
            recovery=lambda offset, npar: verifier.recovery(
                ReadPass.COPY, offset, npar
            ),
        )

        self._events.phase(JobPhase.FINALIZING, "Submitting to CUETools DB")
        try:
            self._ctdb_submission = submit(request, self.cancel)
        except JobCancelled:
            raise
        except Exception as error:
            logger.exception("CTDB submission failed")
            self._ctdb_submission = SubmissionResult(
                SubmissionState.FAILED, f"database access error: {error}"
            )

    def _worst_accuraterip_confidence(self) -> int:
        """The lowest AccurateRip confidence of any track's Copy, as the
        plugin counts it; 0 when a track did not match."""
        confidences = []
        for track in self._results:
            result = track.pass_result(ReadPass.COPY)
            if result is None:
                continue
            confidences.append(
                max((m.confidence for m in result.accuraterip.matches), default=0)
            )
        return min(confidences, default=0)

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
                collect=self._ctdb_submitter is not None
                and ReadPass.COPY in self.plan.operation.passes,
            )
            self.cancel.check()
            self._workspace.create()
            self._repair_capture = begin_capture(self.plan, self._workspace.directory)

            acquisitions = AcquisitionSession(session, self._reading_schedule)
            speed = self.plan.settings.speed
            if not self.plan.settings.read_mode.secure:
                speed = replace(speed, reduce_speed=False)
            control = DriveControl(
                session,
                speed,
                self._warnings.append,
                clock=self._reading_schedule.clock,
            )
            self._drive_control = control
            tray = ExtractionTray(session, self._warnings.append)
            unlocked = False
            restored = False
            try:
                if self.plan.settings.lock_tray:
                    tray.lock(self.cancel)
                control.prepare(self.cancel)
                if self.plan.settings.speed.spin_up:
                    self._events.phase(JobPhase.PREPARING, "Spinning up drive")
                    track = self.plan.tracks[0]
                    available = track.audio.available
                    desired = (
                        self.plan.read_range(track).start
                        + self.plan.settings.read_offset_frames
                    ) // FRAMES_PER_SECTOR
                    end = available.end // FRAMES_PER_SECTOR
                    first = max(
                        available.start // FRAMES_PER_SECTOR, min(desired, end - 1)
                    )
                    count = min(16, self.plan.drive.max_read_sectors, end - first)
                    control.warm_up(
                        acquisitions,
                        SectorAddress(first),
                        SectorCount(count),
                        self.cancel,
                        end=SectorAddress(end),
                    )
                for batch in output_batches(self.plan.output):
                    aborted = ""
                    for kind in self.plan.operation.passes:
                        self.cancel.check()
                        self._pass = kind
                        try:
                            self._run_batch(
                                acquisitions, batch, verifier, skip_reason=aborted
                            )
                        except (TrackReadAborted, TrackReadFailed) as error:
                            aborted = str(error)
                        except TrackSkipped:
                            # As the existing log evidence shows for EAC, a
                            # skipped Test is followed by the track's Copy.
                            pass

                self._current = None
                self._events.phase(JobPhase.FINALIZING, "Finalizing results")
                self.cancel.check()
                if self.plan.operation.writes_audio:
                    self._publish_remaining_cues()
                    self._publish_cover()
                    # Kept WAV files share the first preset's sheet and
                    # playlist; WAV files have their own only without presets.
                    if not self.plan.encodings:
                        self._playlists.extend(
                            publish_wave_playlist(
                                extraction_encoding(self.plan),
                                tuple(self._outputs),
                                self.plan.destination,
                                self._workspace.staging,
                                self.cancel,
                            )
                        )
            finally:
                try:
                    restored = control.restore()
                finally:
                    unlocked = tray.release()

            successful = all(
                result is not None
                and result.status == PassStatus.COMPLETE
                and track.comparison != PassComparison.MISMATCH
                for track in self._results
                for kind in self.plan.operation.passes
                for result in (track.pass_result(kind),)
            )
            if (
                self.plan.settings.eject_when_read
                and successful
                and unlocked
                and restored
            ):
                self.cancel.check()
                if isinstance(session, EjectSession):
                    try:
                        session.eject(self.cancel)
                    except DeviceError as error:
                        self._warnings.append(f"Could not eject the CD: {error}")
                else:
                    self._warnings.append("This drive cannot eject the CD.")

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

        return self._result(phase, failure)

    @property
    def _read_phase(self) -> JobPhase:
        return JobPhase.TESTING if self._pass == ReadPass.TEST else JobPhase.READING

    def _spool_path(self, file: AudioFile) -> Path:
        if self._encoding_batch is not None:
            self._encoding_batch.pcm_directory.mkdir(exist_ok=True)
            return self._encoding_batch.reserve(
                self._encoding_batch.pcm_directory / (file.filename + ".pcm")
            )
        return self._workspace.staging / (file.filename + ".pcm")

    def _run_batch(
        self,
        session: AcquisitionSession,
        batch: OutputBatch,
        verifier: AccurateRipVerifier,
        *,
        skip_reason: str = "",
    ) -> None:
        # File grouping keeps one source pass per track, even when that pass
        # feeds several index files. No synthetic tracks or repeated CRC passes.
        self._events.begin_batch()
        try:
            if skip_reason:
                raise TrackReadAborted(skip_reason)
            with ExitStack() as streams:
                targets: dict[str, ProcessingSink] = {}
                for file in batch.files:
                    if self._pass == ReadPass.TEST:
                        sink = DiscardAudio()
                    else:
                        target = streams.enter_context(
                            self._spool_path(file).open("wb")
                        )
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
        except TrackSkipped as error:
            self._skip_batch(batch, self._pass, str(error))
            raise
        except JobCancelled:
            self._mark_current(TrackStatus.CANCELLED)
            raise
        except (ShortReadError, ReadPositionError) as error:
            # As in EAC, a track that cannot be read is reported in its own
            # block and the extraction goes on with the next.
            self._fail_batch(batch, self._pass, str(error))
            raise TrackReadFailed(str(error)) from error
        except Exception:
            self._mark_current(TrackStatus.FAILED)
            raise
        finally:
            # The read scope has closed and batch-wide skip handling has settled.
            # This is the sole read-result publication boundary, including failure.
            self._events.finish_reads(batch, self._pass, self._results)

        self._events.reading_finished()
        if self._pass == ReadPass.COPY:
            for file in batch.files:
                self.cancel.check()
                try:
                    self._publish_file(
                        file,
                        targets[file.filename].digest(),
                        targets[file.filename].result,
                    )
                except (OSError, wave.Error, OutputIntegrityError) as error:
                    # A file that cannot be written is reported in its item;
                    # the other files are still written, as in EAC.
                    self._output_failed(file, str(error))
        self._current = None

    def _read_batch(
        self,
        session: AcquisitionSession,
        batch: OutputBatch,
        targets: dict[str, ProcessingSink],
        verifier: AccurateRipVerifier,
    ) -> None:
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
                self._events.begin_read(track)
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
                self._events.read_finished(track)

            for file in batch.files:
                track = next(
                    t
                    for t in self.plan.tracks
                    if t.source.number == file.spans[0].track_number
                )
                started = time.monotonic()
                try:
                    targets[file.filename].finish(
                        lambda done, file=file, track=track: self._events.file(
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
                self._events.processing_finished(file)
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

    def _skip_batch(self, batch: OutputBatch, kind: ReadPass, reason: str) -> None:
        # Images and index files share their source reads. Stop the whole batch;
        # never publish an image with a hole or a subset of connected index files.
        for number in batch.tracks:
            self._current = next(
                i
                for i, track in enumerate(self.plan.tracks)
                if track.source.number == number
            )
            previous = self._results[self._current].pass_result(kind)
            read = previous or PassResult(kind, PassStatus.SKIPPED)
            if read.status != PassStatus.COMPLETE:
                read = replace(
                    read,
                    status=PassStatus.SKIPPED,
                    digest=None,
                    checksums=(),
                    accuraterip=NOT_VERIFIED,
                )
            self._record_pass(read)
            self._mark_current(TrackStatus.SKIPPED)
            self._warnings.append(
                f"{kind.value} of track {number:02d} skipped: {reason}"
            )

        if self._ctdb_verifier is not None:
            self._ctdb_verifier.skip_pass(kind)

        for file in batch.files:
            prior = self._file_passes.get((file.filename, kind))
            self._file_passes[file.filename, kind] = replace(
                prior or FilePassResult(file, kind), status=PassStatus.SKIPPED
            )
            if kind == ReadPass.COPY:
                self._unreserved_spool(file).unlink(missing_ok=True)
        self._events.batch_skipped(batch, kind)
        self._current = None

    def _fail_batch(self, batch: OutputBatch, kind: ReadPass, reason: str) -> None:
        """End one batch after a read error; its read result stays recorded."""
        for number in batch.tracks:
            index = next(
                i
                for i, track in enumerate(self.plan.tracks)
                if track.source.number == number
            )
            previous = self._results[index]
            if previous.pass_result(kind) is None:
                self._current = index
                self._record_pass(PassResult(kind, PassStatus.SKIPPED))
                previous = self._results[index]
            if previous.status != TrackStatus.WRITTEN:
                self._results[index] = replace(previous, status=TrackStatus.FAILED)
            self._warnings.append(
                f"{kind.value} of track {number:02d} failed: {reason}"
            )

        if self._ctdb_verifier is not None:
            self._ctdb_verifier.skip_pass(kind)
        if kind == ReadPass.COPY:
            for file in batch.files:
                self._unreserved_spool(file).unlink(missing_ok=True)
        self._events.batch_skipped(batch, kind)
        self._current = None

    def _unreserved_spool(self, file: AudioFile) -> Path:
        if self._encoding_batch is not None:
            return self._encoding_batch.pcm_directory / (file.filename + ".pcm")
        return self._workspace.staging / (file.filename + ".pcm")

    def _output_failed(self, file: AudioFile, reason: str) -> None:
        """Record every planned destination of a file that could not be written."""
        for path in self.plan.file_destinations(file.filename):
            if not any(output.path == path for output in self._outputs):
                self._output_errors.append(OutputError(path, reason))
        numbers = {span.track_number for span in file.spans}
        self._results = [
            replace(track, status=TrackStatus.FAILED)
            if track.number in numbers and track.status != TrackStatus.WRITTEN
            else track
            for track in self._results
        ]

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
            and not self.plan.encodings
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
            write_progress=lambda done: self._events.file(
                JobPhase.WRITING, file, done, tracks[0], rendered_frames=expected.frames
            ),
            check_progress=lambda done: self._events.file(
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
        self._events.file_finished(file)
        if self._encoding_batch is not None:
            self._encoding_batch.submit(
                file, spool, expected, self.cancel, processing=processing
            )

    def _refresh_output_status(self) -> None:
        self._results = list(
            output_tracks(
                self.plan,
                self._workspace.directory,
                tuple(self._results),
                tuple(self._outputs),
            )
        )

    def _publish_cover(self) -> None:
        """EAC's "Write cover image into extraction folder"."""
        pictures = self.plan.tags.pictures
        front = next((p for p in pictures if p.role == 3), None) or next(
            iter(pictures), None
        )
        if front is None or not self.plan.cover_name:
            return
        try:
            media_type = inspect_image(front.data).media_type
        except ValueError as error:
            self._warnings.append(f"The cover image was not written: {error}")
            return
        name = self.plan.cover_filename(media_type)
        if name is None:
            return
        destination = self._workspace.directory / name
        if destination.exists() or destination.is_symlink():
            self._warnings.append(
                f"The cover image was not written: {name} already exists"
            )
            return
        staged = self._workspace.staging / name
        with staged.open("xb") as target:
            target.write(front.data)
        self._cover_images.extend(publish_files(((staged, destination),), self.cancel))

    def _publish_remaining_cues(self) -> None:
        if self.plan.encodings:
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
        self._events.phase(JobPhase.ENCODING, "Waiting for encoded output validation")
        try:
            snapshots, cues = self._encoding_batch.finish(self.cancel)
        finally:
            self._playlists.extend(self._encoding_batch.playlist_paths)
        self._cue_sheets.extend(cues)
        outputs, outcomes, failures = encoded_outputs(snapshots)
        self._outputs.extend(outputs)
        self._encoding_results.extend(outcomes)
        self._output_errors.extend(
            OutputError(outcome.path, outcome.error or outcome.status)
            for outcome in outcomes
            if not any(output.path == outcome.path for output in outputs)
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
        # Only a Test & Copy compares its passes block by block.
        digests = None
        if self.plan.operation == ExtractionOperation.TEST_COPY:
            digests = BlockDigests()
        read_pass(
            session,
            self.plan,
            track,
            self._pass,
            output,
            verifier,
            self.cancel,
            lambda done: self._events.reading(track, self._pass, done),
            lambda event: self._events.recovery(track, self._pass, event),
            self._record_pass,
            self._observe_verification_audio,
            self._repair_capture.write
            if self._repair_capture is not None and self._pass == ReadPass.COPY
            else None,
            timing=lambda source, seconds: measurements.reading(
                track.source.number, source, seconds
            ),
            effort=lambda work: measurements.effort(track.source.number, work),
            speed_control=self._drive_control.observe
            if self._drive_control is not None and self._drive_control.observes_recovery
            else None,
            block_digests=digests,
        )
        if digests is not None:
            self._compare_blocks(track.source.number, digests)
        if self._ctdb_verifier is not None:
            self._ctdb_verifier.finish(self.cancel)

    def _compare_blocks(self, number: int, digests: BlockDigests) -> None:
        """Keep a completed Test's digests, or locate where Copy differs from them."""
        if self._pass == ReadPass.TEST:
            self._test_blocks[number] = digests.result()
            return

        tested = self._test_blocks.pop(number, None)
        if tested is None:
            return
        assert self._current is not None
        previous = self._results[self._current]
        self._results[self._current] = replace(
            previous,
            test_copy_differences=differing_ranges(tested, digests.result()),
        )

    def _observe_verification_audio(
        self, start: int, pcm: bytes, observed: bool
    ) -> None:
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
        elif result.status == PassStatus.SKIPPED:
            status = TrackStatus.SKIPPED
        elif result.status == PassStatus.CANCELLED:
            status = TrackStatus.CANCELLED
        elif result.status == PassStatus.FAILED:
            status = TrackStatus.FAILED
        updated = replace(previous, status=status, passes=passes)
        self._results[self._current] = replace(
            updated, comparison=compare_passes(updated)
        )

    def _mark_current(self, status: TrackStatus) -> None:
        for index, previous in enumerate(self._results):
            if previous.status == TrackStatus.EXTRACTED or (
                index == self._current and previous.status != TrackStatus.WRITTEN
            ):
                self._results[index] = replace(previous, status=status)

    def _run_warnings(self) -> tuple[str, ...]:
        """Every warning of the run, each fact once.

        A fact that several sources report is worded alike by each, such as
        an assumed gap in a CUE sheet and in the run's own notices.
        """
        warnings = (
            self._written_cue_warnings()
            + self.plan.processing_warnings
            + tuple(self._warnings)
            + skipped_turn_notices(tuple(self._results), self.plan.layout)
            + assumed_gap_notices(
                self.plan.layout,
                tuple(track.source.number for track in self.plan.tracks),
            )
            + tuple(
                comparison_warning(track)
                for track in self._results
                if self.plan.operation == ExtractionOperation.TEST_COPY
                and track.comparison != PassComparison.MATCH
            )
        )
        return tuple(dict.fromkeys(warnings))

    def _written_cue_warnings(self) -> tuple[str, ...]:
        """Warnings about the CUE sheets this run wrote; unwritten ones have none."""
        written = {path.name for path in self._cue_sheets}
        return tuple(
            dict.fromkeys(
                warning
                for cue in self.plan.output.cue_sheets
                if cue.filename in written
                for warning in cue.warnings
            )
        )

    def _result(self, phase: JobPhase, failure: JobFailure | None) -> JobResult:
        return JobResult(
            job_id=self.plan.job_id,
            drive_control=self._drive_control.report
            if self._drive_control is not None
            else DriveControlReport(),
            phase=phase,
            virtual_source=self.plan.drive.virtual,
            tracks=tuple(self._results),
            directory=self._workspace.directory if self._workspace.created else None,
            failure=failure,
            offset_description=self.plan.settings.offset_description,
            outputs=tuple(self._outputs),
            cue_sheets=tuple(self._cue_sheets),
            playlists=tuple(dict.fromkeys(self._playlists)),
            cover_images=tuple(self._cover_images),
            warnings=self._run_warnings(),
            operation=self.plan.operation,
            details=RunDetails(
                version=installed_version(),
                started_at=self._started_at,
                finished_at=self._finished_at,
                drive=self.plan.drive,
                layout=self.plan.layout,
                settings=replace(
                    self.plan.settings,
                    missing_samples=self.plan.effective_missing_samples,
                ),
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
                output_sets=self.plan.output_sets,
            ),
            log_path=self._workspace.log_path
            if self._workspace.created and self.plan.write_report
            else None,
            preset_logs=tuple(
                PresetLog(preset.identifier, path)
                for preset, path in self._workspace.preset_log_paths
            )
            if self._workspace.created and self.plan.write_report
            else (),
            encodings=tuple(self._encoding_results),
            output_errors=tuple(self._output_errors),
            ctdb=self._ctdb_verifier.results() if self._ctdb_verifier else (),
            ctdb_submission=self._ctdb_submission,
            repair_audio=self._repair_audio,
            file_passes=tuple(self._file_passes.values()),
            encoding_tasks=self._encoding_batch.identifiers
            if self._encoding_batch
            else (),
            retained_audio=tuple(self._encoding_batch.pcm_directory.glob("*.pcm"))
            if self._encoding_batch
            else (),
        )
