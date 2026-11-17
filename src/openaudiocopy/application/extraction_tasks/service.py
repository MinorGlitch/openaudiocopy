"""Durable orchestration around the existing extraction and publication pipeline."""

import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from threading import Lock

from openaudiocopy.application.disc_codes import prepare_disc_codes
from openaudiocopy.application.extraction_records import ExtractionRecords
from openaudiocopy.application.recovery.database import recover_candidate
from openaudiocopy.application.recovery.results import combine_attempts
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.devices import AudioDrive, DeviceError
from openaudiocopy.core.extraction.saved_audio import SavedAudio
from openaudiocopy.core.jobs.model import (
    JobFailure,
    JobPhase,
    JobResult,
    TrackResult,
    TrackStatus,
)
from openaudiocopy.core.jobs.outputs import encoded_outputs, output_tracks
from openaudiocopy.core.jobs.progress import ExtractionProgress, ProgressSink
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.recovery import RecoveryQuality
from openaudiocopy.core.planning.plan import ExtractionPlan
from openaudiocopy.encoding.model import EncodingStatus
from openaudiocopy.encoding.queue import EncodingQueue
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.external.accuraterip.provider import AccurateRipProvider
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.outputs.replacement import ReplacementJournal
from openaudiocopy.outputs.saved_audio import SavedAudioStore, plan_key
from openaudiocopy.outputs.workspace import JobWorkspace

from .history import prepare_history, save_history
from .model import ExtractionTask, TaskStatus
from .preparation import prepare_verification
from .publication import prepare_publication
from .store import ExtractionStore
from .validation import check_directory, check_outputs, recover_append, validate_resume
from .working import open_saved_audio


class ExtractionTasks:
    def __init__(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.store = ExtractionStore(directory / "extractions.sqlite3")
        try:
            self.publications = JobStore(directory / "extraction-publications.sqlite3")
        except BaseException:
            self.store.close()
            raise
        self._journal = ReplacementJournal(self.publications)
        self._running = Lock()

    @contextmanager
    def _claim(self) -> Iterator[None]:
        if not self._running.acquire(blocking=False):
            raise RuntimeError("An extraction operation is already running")
        try:
            yield
        finally:
            self._running.release()

    def start(
        self,
        plan: ExtractionPlan,
        drive: AudioDrive,
        cancel: CancellationToken,
        progress: ProgressSink,
        provider: AccurateRipProvider | None = None,
        mode: FetchMode = FetchMode.OFFLINE,
        ctdb_provider: CTDBProvider | None = None,
        records: ExtractionRecords | None = None,
        prepared: Callable[[ExtractionPlan], None] | None = None,
    ) -> JobResult:
        with self._claim():
            JobWorkspace(plan).check_available()
            events = ExtractionProgress(plan, progress)
            notices: tuple[str, ...] = ()
            preparation_failure = None
            try:
                if plan.output.cue_sheets and plan.cue_metadata.read_codes:
                    events.phase(
                        JobPhase.PREPARING,
                        "Reading disc catalog number and track ISRCs",
                    )
                    preparation = prepare_disc_codes(plan, drive, cancel)
                    plan, notices = preparation.plan, preparation.notices
            except JobCancelled:
                pass
            except DeviceError as error:
                preparation_failure = JobFailure(error.code.value, str(error))
            except (OSError, ValueError) as error:
                preparation_failure = JobFailure("disc_metadata", str(error))
            events.plan = plan
            if prepared is not None:
                prepared(plan)
            working = plan.destination / f".oac-extraction-{plan.job_id}"
            working.mkdir(mode=0o700)
            info = working.stat()
            task = ExtractionTask(
                plan=plan,
                working=working,
                device=info.st_dev,
                inode=info.st_ino,
                records=records,
                notices=notices,
            )
            self.store.save(task)
            return self._operation(
                task,
                events,
                lambda: self._run(
                    task,
                    drive,
                    cancel,
                    events,
                    provider,
                    mode,
                    ctdb_provider,
                    records,
                    preparation_failure=preparation_failure,
                ),
            )

    def resume(
        self,
        identifier: str,
        drive: AudioDrive | None,
        cancel: CancellationToken,
        progress: ProgressSink,
        provider: AccurateRipProvider | None = None,
        mode: FetchMode = FetchMode.OFFLINE,
        ctdb_provider: CTDBProvider | None = None,
        records: ExtractionRecords | None = None,
        quality: RecoveryQuality | None = None,
    ) -> JobResult:
        with self._claim():
            task = self.store.load(identifier)
            events = ExtractionProgress(task.plan, progress)
            if task.status in (
                TaskStatus.PUBLISHING,
                TaskStatus.CLEANING,
                TaskStatus.HISTORY,
            ):
                return self._operation(
                    task, events, lambda: self._finish(task, cancel, records)
                )
            if task.status not in (TaskStatus.READING, TaskStatus.PAUSED):
                raise ValueError("This extraction cannot be resumed")
            if task.encoding_pending:
                return self._operation(
                    task, events, lambda: self._resume_encoding(task, cancel, events)
                )
            if drive is None:
                raise ValueError("Insert the disc used for this extraction")
            task, drive = validate_resume(task, drive, cancel)
            if task.publication is not None:
                self._journal.cleanup_completed(task.publication, cancel)
            self._retire_encoding(task, cancel)
            for number in range(task.attempt + 1):
                old_attempt = task.working / f"attempt-{number}"
                if old_attempt.exists() or old_attempt.is_symlink():
                    shutil.rmtree(old_attempt)
            plan = task.plan
            if quality is not None:
                if quality.attempts < plan.settings.secure.quality.attempts:
                    raise ValueError(
                        "Recovery quality cannot reduce an existing retry budget"
                    )
                plan = replace(
                    plan,
                    settings=replace(
                        plan.settings,
                        secure=replace(plan.settings.secure, quality=quality),
                    ),
                )
            saved = replace(task.saved, plan_key=plan_key(plan)) if task.saved else None
            task = replace(
                task,
                plan=plan,
                saved=saved,
                previous=task.current or task.previous or task.result,
                current=None,
                publication=None,
                publication_result=None,
                attempt=task.attempt + 1,
                status=TaskStatus.READING,
                error="",
            )
            self.store.save(task)
            events.plan = task.plan
            return self._operation(
                task,
                events,
                lambda: self._run(
                    task, drive, cancel, events, provider, mode, ctdb_provider, records
                ),
            )

    def recover(
        self,
        identifier: str,
        drive: AudioDrive,
        cancel: CancellationToken,
        progress: ProgressSink,
        *,
        accuraterip: AccurateRipProvider | None,
        ctdb: CTDBProvider | None,
        mode: FetchMode,
    ) -> JobResult:
        with self._claim():
            task = self.store.load(identifier)
            if task.status != TaskStatus.PAUSED:
                raise ValueError(
                    "Finish the pending extraction before database recovery"
                )
            events = ExtractionProgress(task.plan, progress)
            task, drive = validate_resume(task, drive, cancel)
            if task.result is None or task.saved is None:
                raise ValueError("This extraction has no recovery audio")
            return self._operation(
                task,
                events,
                lambda: self._recover(
                    task, drive, cancel, events, accuraterip, ctdb, mode
                ),
            )

    def _recover(
        self,
        task: ExtractionTask,
        drive: AudioDrive,
        cancel: CancellationToken,
        events: ExtractionProgress,
        accuraterip: AccurateRipProvider | None,
        ctdb: CTDBProvider | None,
        mode: FetchMode,
    ) -> JobResult:
        assert task.result is not None and task.saved is not None
        if task.publication is not None:
            self._journal.cleanup_completed(task.publication, cancel)
        saved = SavedAudioStore.reopen(task.saved, task.plan, cancel)
        task = replace(task, attempt=task.attempt + 1)
        current = task.result

        def checkpoint(result: JobResult) -> None:
            nonlocal current
            current = result

        def changed() -> None:
            nonlocal task
            task = replace(
                task, current=current, saved=saved.snapshot(), append_limit=None
            )
            self.store.save(task)

        def appending(audio: SavedAudio, limit: int) -> None:
            nonlocal task
            task = replace(task, saved=audio, append_limit=limit)
            self.store.save(task)

        saved.changed, saved.appending = changed, appending
        assert task.result is not None
        result = recover_candidate(
            task.plan,
            task.result,
            drive,
            cancel,
            lambda message: events.phase(JobPhase.FINALIZING, message),
            accuraterip=accuraterip,
            ctdb=ctdb,
            mode=mode,
            saved_store=saved,
            checkpoint=checkpoint,
            working_directory=task.working,
        )
        task = replace(
            task,
            current=result,
            saved=saved.snapshot(),
            append_limit=None,
            status=TaskStatus.PUBLISHING,
            publication=f"extraction-{task.identifier}-{task.attempt}",
        )
        self.store.save(task)
        return self._finish(task, CancellationToken())

    def _retire_encoding(self, task: ExtractionTask, cancel: CancellationToken) -> None:
        database = task.working / "encodings.sqlite3"
        if not database.exists():
            return
        queue = EncodingQueue(database=database)
        try:
            snapshots = queue.snapshots()
            queue.wait(tuple(item.identifier for item in snapshots), cancel)
            for batch in tuple(queue.store.batches()):
                queue.discard_batch(batch.identifier)
        finally:
            queue.close()

    def _resume_encoding(
        self,
        task: ExtractionTask,
        cancel: CancellationToken,
        events: ExtractionProgress,
    ) -> JobResult:
        check_directory(task)
        check_outputs(task, cancel)
        current = task.current
        assert current is not None and current.directory is not None
        if task.publication is not None:
            self._journal.cleanup_completed(task.publication, cancel)
        queue = EncodingQueue(
            task.plan.encoding_workers, database=task.working / "encodings.sqlite3"
        )
        try:
            snapshots = queue.snapshots(current.encoding_tasks)
            if {item.identifier for item in snapshots} != set(current.encoding_tasks):
                raise ValueError("Saved encoding tasks are incomplete")
            events.phase(JobPhase.ENCODING, "Finishing encoded output validation")
            queue.finish_extraction(current.encoding_tasks)
            for item in snapshots:
                cancel.check()
                if item.status != EncodingStatus.COMPLETE or item.error:
                    queue.retry(item.identifier)
            snapshots = queue.wait(current.encoding_tasks, cancel)
            outputs, outcomes, failures = encoded_outputs(snapshots)
            combined = {item.path: item for item in current.outputs}
            combined.update((item.path, item) for item in outputs)
            batches = {
                item.request.batch_id for item in snapshots if item.request.batch_id
            }
            cues = list(current.cue_sheets)
            playlists = list(current.playlists)
            for item in snapshots:
                if item.status == EncodingStatus.COMPLETE:
                    cues.extend(
                        item.request.destination.parent / cue.filename
                        for cue in item.request.companions
                    )
            for batch in batches:
                cues.extend(queue.completion.paths(batch))
                playlists.extend(queue.completion.playlist_paths(batch))
            tracks = output_tracks(
                task.plan, current.directory, current.tracks, tuple(combined.values())
            )
            if not failures and not all(track.output_checked for track in tracks):
                failures = ("The complete planned output set was not validated",)
            phase = (
                JobPhase.CANCELLED
                if cancel.cancelled
                else JobPhase.FAILED
                if failures
                else JobPhase.COMPLETED
            )
            result = replace(
                current,
                phase=phase,
                failure=JobFailure("encoding_failed", "; ".join(failures))
                if failures and not cancel.cancelled
                else None,
                outputs=tuple(combined.values()),
                encodings=outcomes,
                tracks=tracks,
                cue_sheets=tuple(dict.fromkeys(cues)),
                playlists=tuple(dict.fromkeys(playlists)),
                retained_audio=tuple(
                    path for path in current.retained_audio if path.exists()
                ),
            )
        finally:
            queue.close()
        task = replace(
            task,
            current=result,
            attempt=task.attempt + 1,
            status=TaskStatus.PUBLISHING,
            publication=f"extraction-{task.identifier}-{task.attempt + 1}",
        )
        self.store.save(task)
        return self._finish(task, CancellationToken())

    def _operation(
        self,
        task: ExtractionTask,
        events: ExtractionProgress,
        action: Callable[[], JobResult],
    ) -> JobResult:
        try:
            result = action()
        except Exception as error:
            task = self.store.load(task.identifier)
            original = task.current or task.result
            result = original or JobResult(
                job_id=task.identifier,
                phase=JobPhase.FAILED,
                virtual_source=task.plan.drive.virtual,
                operation=task.plan.operation,
                tracks=tuple(
                    TrackResult(t.source.number, t.title) for t in task.plan.tracks
                ),
                directory=None,
            )
            published = dict(task.published)
            previous = task.result
            result = replace(
                result,
                phase=JobPhase.CANCELLED
                if isinstance(error, JobCancelled)
                else JobPhase.FAILED,
                failure=None
                if isinstance(error, JobCancelled)
                else JobFailure("publication", str(error)),
                directory=task.plan.output_directory if published else None,
                outputs=tuple(o for o in previous.outputs if o.path in published)
                if previous
                else (),
                cue_sheets=tuple(p for p in previous.cue_sheets if p in published)
                if previous
                else (),
                playlists=tuple(p for p in previous.playlists if p in published)
                if previous
                else (),
                encodings=(),
                encoding_tasks=(),
                retained_audio=(),
                repair_audio=None,
                log_path=previous.log_path
                if previous and previous.log_path in published
                else None,
                saved_audio=task.saved,
                tracks=tuple(
                    replace(
                        t,
                        status=TrackStatus.EXTRACTED
                        if t.status == TrackStatus.WRITTEN
                        else t.status,
                        output=None,
                        output_checked=False,
                        file_range=None,
                    )
                    for t in result.tracks
                ),
            )
            if result.directory is not None:
                result = replace(
                    result,
                    tracks=output_tracks(
                        task.plan,
                        result.directory,
                        result.tracks,
                        result.outputs,
                    ),
                )
            self.store.save(replace(task, error=str(error)))
        events.finish(result)
        return result

    def _run(
        self,
        task: ExtractionTask,
        drive: AudioDrive,
        cancel: CancellationToken,
        events: ExtractionProgress,
        provider: AccurateRipProvider | None,
        mode: FetchMode,
        ctdb_provider: CTDBProvider | None,
        records: ExtractionRecords | None,
        *,
        preparation_failure: JobFailure | None = None,
    ) -> JobResult:
        encoding_queue = None
        try:
            if task.plan.encodings:
                encoding_queue = EncodingQueue(
                    task.plan.encoding_workers,
                    database=task.working / "encodings.sqlite3",
                )
            attempt = task.working / f"attempt-{task.attempt}"
            attempt.mkdir()
            plan = replace(task.plan, destination=attempt)
            saved = open_saved_audio(task, plan, cancel)
            task = replace(task, saved=saved.snapshot())
            self.store.save(task)

            def checkpoint(result: JobResult) -> None:
                nonlocal task
                if task.previous is not None:
                    result = combine_attempts(task.previous, result)
                task = replace(
                    task, current=result, saved=saved.snapshot(), append_limit=None
                )
                self.store.save(task)

            def appending(audio: SavedAudio, limit: int) -> None:
                nonlocal task
                task = replace(task, saved=audio, append_limit=limit)
                self.store.save(task)

            saved.appending = appending
            verification = prepare_verification(
                plan,
                cancel,
                events,
                provider if preparation_failure is None else None,
                ctdb_provider if preparation_failure is None else None,
                mode,
            )
            result = ExtractionJob(
                plan,
                drive,
                cancel,
                events,
                accuraterip=verification.accuraterip,
                ctdb=verification.ctdb,
                ctdb_recovery_loader=verification.recovery,
                encoding_queue=encoding_queue,
                preparation_notices=task.notices,
                saved_audio=saved,
                checkpoint=checkpoint,
            ).run(preparation_failure=preparation_failure)
            checkpoint(result)
            if result.directory is None:
                task = replace(task, status=TaskStatus.PAUSED, result=task.current)
                self.store.save(task)
                assert task.current is not None
                return task.current
            task = replace(
                task,
                status=TaskStatus.PUBLISHING,
                publication=f"extraction-{task.identifier}-{task.attempt}",
            )
            self.store.save(task)
        finally:
            if encoding_queue is not None:
                encoding_queue.close()
        return self._finish(task, CancellationToken(), records)

    def _finish(
        self,
        task: ExtractionTask,
        cancel: CancellationToken,
        records: ExtractionRecords | None = None,
    ) -> JobResult:
        if task.records is None and records is not None:
            task = replace(task, records=records)
        if task.status == TaskStatus.HISTORY:
            task = save_history(task, self.store)
            if not task.history_pending:
                self.store.save(replace(task, status=TaskStatus.COMPLETE))
            assert task.result is not None
            return task.result
        if task.status == TaskStatus.CLEANING:
            task = save_history(task, self.store)
            assert task.result is not None
            self._cleanup(task, cancel)
            return task.result
        check_directory(task)
        assert task.publication is not None
        publication = task.publication
        document = self.publications.publication("replace:" + publication)
        if document is None:
            check_outputs(task, cancel)
            task = prepare_history(task, self.store)
            result, replacements, staging = prepare_publication(task, cancel)
            task = replace(task, publication_result=result)
            self.store.save(task)
            self._journal.register(publication, replacements, staging)
        self._journal.finish(publication, cancel)
        document = self.publications.publication("replace:" + publication)
        assert document is not None and task.publication_result is not None
        published = dict(task.published)
        published.update(
            (Path(item["destination"]), item["sha256"]) for item in document["items"]
        )
        result = task.publication_result
        if result.saved_audio is not None:
            audio_paths = (
                {item.path for item in result.outputs}
                | set(result.cue_sheets)
                | set(result.playlists)
            )
            result = replace(
                result,
                saved_audio=replace(
                    result.saved_audio,
                    output_hashes=tuple(
                        (path, digest)
                        for path, digest in published.items()
                        if path in audio_paths
                    ),
                ),
            )
        complete = result.phase == JobPhase.COMPLETED or any(
            recovery.completed for recovery in result.database_recovery
        )
        if complete:
            result = replace(result, saved_audio=None)
        task = replace(
            task,
            result=result,
            publication_result=None,
            published=tuple(published.items()),
            saved=result.saved_audio if not complete else task.saved,
            status=TaskStatus.CLEANING if complete else TaskStatus.PAUSED,
        )
        self.store.save(task)
        if complete:
            try:
                self._cleanup(task, cancel)
            except (OSError, ValueError) as error:
                self.store.save(replace(task, error=str(error)))
        assert task.result is not None
        return task.result

    def _cleanup(self, task: ExtractionTask, cancel: CancellationToken) -> None:
        check_outputs(task, cancel)
        if task.working.exists() or task.working.is_symlink():
            check_directory(task)
            # The private directory contains only this job's generated working files.
            # Preserve all public files, including any retained CTDB repair source.
            shutil.rmtree(task.working)
        self.store.save(
            replace(
                task,
                status=TaskStatus.HISTORY
                if task.history_pending
                else TaskStatus.COMPLETE,
                saved=None,
                current=None,
                previous=None,
            )
        )

    def discard(self, identifier: str, cancel: CancellationToken) -> None:
        with self._claim():
            task = self.store.load(identifier)
            check_directory(task)
            recover_append(task, cancel)
            if task.saved is not None and set(task.saved.path.parent.iterdir()) != {
                task.saved.path
            }:
                raise ValueError("The saved-audio folder contains unrelated files")
            # Refusal must precede deleting anything that Resume could need.
            if task.status == TaskStatus.PUBLISHING:
                raise ValueError(
                    "Finish output publication before discarding working audio"
                )
            self.store.save(replace(task, status=TaskStatus.DISCARDING))
            shutil.rmtree(task.working)
            self.store.remove(identifier)

    def reconcile(self, cancel: CancellationToken) -> None:
        """Finish committed publication/cleanup without starting any drive reads."""
        with self._claim():
            for task in self.store.pending():
                cancel.check()
                try:
                    if task.status in (
                        TaskStatus.PUBLISHING,
                        TaskStatus.CLEANING,
                        TaskStatus.HISTORY,
                    ):
                        self._finish(task, cancel)
                    elif task.status == TaskStatus.DISCARDING:
                        if task.working.exists() or task.working.is_symlink():
                            check_directory(task)
                            shutil.rmtree(task.working)
                        self.store.remove(task.identifier)
                    elif task.history_pending:
                        save_history(task, self.store)
                except (OSError, ValueError) as error:
                    self.store.save(replace(task, error=str(error)))

    def retained_bytes(self, task: ExtractionTask) -> int:
        if task.status in (TaskStatus.CLEANING, TaskStatus.HISTORY) and not (
            task.working.exists() or task.working.is_symlink()
        ):
            return 0
        check_directory(task)
        return sum(
            path.stat().st_size
            for path in task.working.rglob("*")
            if path.is_file() and not path.is_symlink()
        )

    def close(self) -> None:
        with self._claim():
            self.publications.close()
            self.store.close()
