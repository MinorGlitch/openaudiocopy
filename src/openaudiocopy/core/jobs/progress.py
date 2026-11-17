"""Own extraction event sequencing, measured progress and completion delivery."""

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from openaudiocopy.core.models.operation import ReadPass
from openaudiocopy.core.models.output import AudioFile
from openaudiocopy.core.models.recovery import (
    RECOVERY_ROUND,
    RecoveryPhase,
    RecoveryProgress,
)
from openaudiocopy.core.models.units import SampleFrameCount
from openaudiocopy.core.planning.batches import OutputBatch
from openaudiocopy.core.planning.plan import ExtractionPlan, PlannedTrack

from .model import (
    TERMINAL_PHASES,
    JobPhase,
    JobProgress,
    JobResult,
    PassStatus,
    TrackResult,
)

logger = logging.getLogger(__name__)
ProgressSink = Callable[[JobProgress], None]
ZERO_FRAMES = SampleFrameCount(0)


@dataclass(slots=True)
class _ReadProgress:
    done: SampleFrameCount = ZERO_FRAMES
    recovery: RecoveryProgress | None = None


class ExtractionProgress:
    def __init__(
        self,
        plan: ExtractionPlan,
        sink: ProgressSink | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.plan = plan
        self._sink = sink
        self._clock = clock if clock is not None else time.monotonic
        self._sequence = 0
        self._last_emit = 0.0
        self._last_key: tuple[JobPhase, int | None, str | None] | None = None
        self._finished = False
        self._finished_work = 0
        self._batch_work = 0
        self._work_done = 0
        self._reads: dict[int, _ReadProgress] = {}

    def phase(self, phase: JobPhase, message: str) -> None:
        if phase in TERMINAL_PHASES:
            raise ValueError("Terminal progress requires the final job result")
        self._emit(phase, message)

    def begin_batch(self) -> None:
        self._batch_work = 0
        self._reads = {}

    def begin_read(self, track: PlannedTrack) -> None:
        self._reads[track.source.number] = _ReadProgress()

    @staticmethod
    def _read_phase(kind: ReadPass) -> JobPhase:
        return JobPhase.TESTING if kind == ReadPass.TEST else JobPhase.READING

    def reading(
        self, track: PlannedTrack, kind: ReadPass, done: SampleFrameCount
    ) -> None:
        state = self._reads[track.source.number]
        state.done = done
        # Accepted coverage can shrink after a later contradiction. Do not turn
        # progress into a monotonic high-water mark that hides withdrawn audio.
        self._work_done = self._finished_work + self._batch_work + done
        phase = self._read_phase(kind)
        self._emit(
            phase,
            f"{phase.value}: track {track.source.number:02d}",
            track,
            done,
            recovery=state.recovery,
        )

    def recovery(
        self, track: PlannedTrack, kind: ReadPass, event: RecoveryProgress
    ) -> None:
        state = self._reads[track.source.number]
        previous_phase = (
            state.recovery.phase if state.recovery else RecoveryPhase.CHECKING
        )
        transition = event.phase != previous_phase
        round_finished = (
            event.phase != RecoveryPhase.CHECKING
            and event.attempt % RECOVERY_ROUND == 0
        )
        state.recovery = event
        self._emit(
            self._read_phase(kind),
            f"Secure {kind.value.lower()}: track {track.source.number:02d}",
            track,
            state.done,
            recovery=event,
            force=transition or round_finished,
        )

    def read_finished(self, track: PlannedTrack) -> None:
        self._batch_work += self.plan.read_range(track).frames

    def processing_finished(self, file: AudioFile) -> None:
        if file.processing.deferred:
            self._batch_work += file.frames

    def reading_finished(self) -> None:
        self._finished_work += self._batch_work
        self._batch_work = 0
        self._work_done = self._finished_work

    def batch_skipped(self, batch: OutputBatch, kind: ReadPass) -> None:
        # Scheduled work advances past a skipped batch; its measured read
        # coverage remains separate and is never filled in as accepted audio.
        work = sum(
            self.plan.read_range(track).frames
            for track in self.plan.tracks
            if track.source.number in batch.tracks
        )
        for file in batch.files:
            if file.processing.deferred:
                work += file.frames
            if kind == ReadPass.COPY and (
                not self.plan.encodings or self.plan.keep_wave
            ):
                work += 2 * file.frames
        self._finished_work += work
        self._batch_work = 0
        self._work_done = self._finished_work

    def finish_reads(
        self, batch: OutputBatch, kind: ReadPass, results: Sequence[TrackResult]
    ) -> None:
        """Emit settled pass results once, after batch exception handling."""
        for track, result in zip(self.plan.tracks, results, strict=True):
            if track.source.number not in batch.tracks:
                continue
            read = result.pass_result(kind)
            if read is None or read.status in (
                PassStatus.NOT_STARTED,
                PassStatus.READING,
            ):
                continue
            state = self._reads.get(track.source.number, _ReadProgress())
            self._emit(
                self._read_phase(kind),
                f"{kind.value} of track {track.source.number:02d}: "
                f"{read.status.value.lower()}",
                track,
                state.done,
                track_result=result,
            )

    def file(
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
        self._work_done = self._finished_work + self._batch_work + prior + work
        self._emit(
            phase,
            f"{phase.value}: {file.filename}",
            track,
            done,
            total=actual,
            filename=file.filename,
        )

    def file_finished(self, file: AudioFile) -> None:
        self._finished_work += 2 * file.frames
        self._work_done = self._finished_work

    def finish(self, result: JobResult) -> None:
        if result.phase not in TERMINAL_PHASES:
            raise ValueError("Job completion requires a terminal result")
        message = result.failure.message if result.failure else result.phase.value
        self._emit(result.phase, message, force=True)

    def _emit(
        self,
        phase: JobPhase,
        message: str,
        track: PlannedTrack | None = None,
        done: SampleFrameCount = ZERO_FRAMES,
        *,
        total: SampleFrameCount | None = None,
        recovery: RecoveryProgress | None = None,
        track_result: TrackResult | None = None,
        filename: str | None = None,
        force: bool = False,
    ) -> None:
        if self._finished:
            raise RuntimeError("Extraction progress is already complete")
        now = self._clock()
        number = track.source.number if track else None
        if total is None:
            if track is None:
                total = ZERO_FRAMES
            elif phase in (JobPhase.READING, JobPhase.TESTING):
                total = self.plan.read_range(track).frames
            else:
                total = track.frames
        key = phase, number, filename
        if (
            not force
            and track_result is None
            and key == self._last_key
            and done != total
            and now - self._last_emit < 0.05
        ):
            return

        self._last_key, self._last_emit = key, now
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
            recovery=recovery,
            track_result=track_result,
            filename=filename,
        )
        if phase in TERMINAL_PHASES:
            self._finished = True
        if self._sink is not None:
            try:
                self._sink(event)
            except Exception:
                logger.exception("Progress observer failed")
