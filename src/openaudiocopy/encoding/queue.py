"""Bounded encoding workers with explicit ownership of shared temporary PCM files."""

import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from threading import RLock
from uuid import uuid4

from openaudiocopy.core.control import (
    CancellationToken,
    ChangeSignal,
    JobCancelled,
    wait_until,
)
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.persistence.documents import report_header

from .adapter import adapter_for
from .attempt import AttemptRunner, EncoderChanged
from .completion import BatchCompletion
from .maintenance import QueueMaintenance
from .model import (
    TERMINAL,
    AudioFileInput,
    EncodingRequest,
    EncodingSnapshot,
    EncodingStatus,
    PcmInput,
)
from .pcm_files import PcmFiles, check_workspace, discard_workspace, output_location
from .publication import InvalidDependency, Publications
from .report import diagnostic_directory, task_document, write_conversion_report
from .store import BatchRecord, JobStore


@dataclass(slots=True)
class _Entry:
    snapshot: EncodingSnapshot
    cancel: CancellationToken
    future: Future[None] | None = None


class EncodingQueue:
    def __init__(self, workers: int = 1, *, database: Path | None = None) -> None:
        if type(workers) is not int or not 1 <= workers <= 4:
            raise ValueError("Use one to four encoding workers")
        self.workers = workers
        self._pool = ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="encoder"
        )
        self._entries: dict[str, _Entry] = {}
        self._lock = RLock()
        self._paused = False
        # Notified when a task or cleanup settles, or pausing changes.
        self._changed = ChangeSignal()
        self.store = JobStore(database)
        self.pcm_files = PcmFiles(self.store)
        self.publications = Publications(self.store)
        self.completion = BatchCompletion(self.store, self.publications)
        self.runner = AttemptRunner(self.publications)
        self._active_batches: set[str] = set()
        self.maintenance = QueueMaintenance(
            self.store,
            self.completion.replacements,
            self._changed,
        )
        self._closing = False
        self._closed = False
        for snapshot in self.store.tasks(recover=True):
            self._entries[snapshot.identifier] = _Entry(snapshot, CancellationToken())
        self.maintenance.start(self._pool)

    @property
    def closed(self) -> bool:
        return self._closed

    def _check_open(self) -> None:
        if self._closed or self._closing:
            raise ValueError("The encoding queue is closed or shutting down")

    def register_batch(self, batch: BatchRecord) -> None:
        self._check_open()
        self.store.add_batch(batch)
        self._active_batches.add(batch.identifier)

    def interrupted_batches(self) -> tuple[tuple[str, Path, int], ...]:
        result = []
        for batch in self.store.batches():
            if batch.identifier in self._active_batches:
                continue
            produced = {
                item.request.source_filename
                for item in self.store.tasks(include_hidden=True)
                if item.request.batch_id == batch.identifier
            }
            missing = len(set(batch.expected_files) - produced)
            if missing:
                result.append((batch.identifier, batch.directory, missing))
        return tuple(result)

    def discard_batch(self, identifier: str) -> None:
        with self._lock:
            members = tuple(
                item.identifier
                for item in self.snapshots()
                if item.request.batch_id == identifier
            )
            futures = tuple(self._entries[key].future for key in members)
            if any(future is not None and not future.done() for future in futures):
                raise ValueError("Wait for this batch to finish before discarding it")
            if self.maintenance.busy:
                raise ValueError(
                    "Wait for pending cleanup before discarding this batch"
                )
            batch = next(
                item for item in self.store.batches() if item.identifier == identifier
            )
            check_workspace(batch.workspace)
            replacement = self.completion.replacements
            replacement.validate_working_directory(identifier)
            sources = tuple(
                Path(row["path"])
                for row in self.store.sources()
                if row["batch_id"] == identifier
            )
            # Refusing any ownership check must preserve every resumable member.
            for key in members:
                self.runner.validate_cleanup(key)
            for source in sources:
                self.pcm_files.validate_discard(source, deliberate=True)
            replacement.validate_discard(identifier)

            replacement.discard(identifier)
            for key in members:
                self.runner.cleanup(key)
            for source in sources:
                self.pcm_files.discard(source, deliberate=True)
            replacement.cleanup_discarded(identifier)
            discard_workspace(batch.workspace)
            # Visible and persisted task records change only after all filesystem work.
            with self.store.transaction():
                for key in members:
                    self.store.remove(key)
                self.store.remove_batch(identifier)
                self.store.prune_deleted()
            for key in members:
                del self._entries[key]
            self._active_batches.discard(identifier)

    def producer_finished(self, identifier: str) -> None:
        self.store.finish_batch(identifier)
        self._active_batches.discard(identifier)

    def configure(self, workers: int) -> None:
        self._check_open()
        if type(workers) is not int or not 1 <= workers <= 4:
            raise ValueError("Use one to four encoding workers")
        with self._lock:
            if self.busy:
                raise ValueError("Wait for active encoders before changing concurrency")
            if workers != self.workers:
                self._pool.shutdown(wait=True)
                self.workers = workers
                self._pool = ThreadPoolExecutor(
                    max_workers=workers, thread_name_prefix="encoder"
                )

    @property
    def busy(self) -> bool:
        with self._lock:
            return self.maintenance.busy or any(
                e.future is not None and not e.future.done()
                for e in self._entries.values()
            )

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    def pause(self, paused: bool) -> None:
        with self._lock:
            self._paused = paused
        self._changed.notify()

    def snapshots(
        self, identifiers: tuple[str, ...] | None = None
    ) -> tuple[EncodingSnapshot, ...]:
        with self._lock:
            return tuple(
                entry.snapshot
                for identifier, entry in self._entries.items()
                if identifiers is None or identifier in identifiers
            )

    def submit(
        self,
        requests: tuple[EncodingRequest, ...],
        cancel: CancellationToken,
        *,
        in_extraction: bool = False,
        deferred: bool = False,
        batch: BatchRecord | None = None,
    ) -> tuple[str, ...]:
        self._check_open()
        if not requests:
            return ()
        requests = tuple(
            replace(
                request,
                source=replace(request.source, path=request.source.path.absolute()),
                destination=request.destination.absolute(),
            )
            for request in requests
        )

        # Limit queued source files; several output presets can share one source.
        def room() -> bool:
            cancel.check()
            return self._queued_sources() < self.workers * 2

        while True:
            wait_until(room, cancel, self._changed)
            with self._lock:
                if room():
                    sources = {request.source.path for request in requests}
                    if any(
                        entry.snapshot.request.source.path in sources
                        and isinstance(entry.snapshot.request.source, PcmInput)
                        for entry in self._entries.values()
                    ):
                        raise ValueError(
                            "This PCM already has registered consumers. "
                            "Submit all presets together, or resume the existing task."
                        )
                    entries = []
                    for request in requests:
                        request = replace(
                            request,
                            output_location=output_location(request.destination),
                        )
                        entry = _Entry(
                            EncodingSnapshot(
                                uuid4().hex, request, in_extraction=in_extraction
                            ),
                            CancellationToken(),
                        )
                        entries.append(entry)
                    with self.store.transaction():
                        if batch is not None:
                            if any(r.batch_id != batch.identifier for r in requests):
                                raise ValueError(
                                    "Conversion requests do not belong to this batch"
                                )
                            self.store.add_batch(batch)
                        for source in {r.source.path for r in requests}:
                            request = next(
                                r for r in requests if r.source.path == source
                            )
                            if isinstance(request.source, PcmInput):
                                self.pcm_files.seal(source, request.batch_id)
                        self.store.add_tasks(tuple(e.snapshot for e in entries))
                    for entry in entries:
                        self._entries[entry.snapshot.identifier] = entry
                    for directory in {
                        diagnostic_directory(e.snapshot.request) for e in entries
                    }:
                        try:
                            self._record(directory)
                        except OSError:
                            logging.getLogger(__name__).warning(
                                "Initial encoding diagnostic could not be written",
                                exc_info=True,
                            )
                    # Register every consumer before any worker can release its source.
                    if not deferred:
                        for entry in entries:
                            self._submit(entry)
                    return tuple(e.snapshot.identifier for e in entries)

    def _queued_sources(self) -> int:
        with self._lock:
            return len(
                {
                    e.snapshot.request.source.path
                    for e in self._entries.values()
                    if e.future is not None and not e.future.done()
                }
            )

    def _submit(self, entry: _Entry) -> None:
        entry.future = self._pool.submit(self._run, entry)
        entry.future.add_done_callback(lambda _: self._changed.notify())

    def retry_cleanup(self) -> None:
        self._check_open()
        self.maintenance.start(self._pool)

    def _check_prepared(self, snapshot: EncodingSnapshot) -> None:
        if snapshot.request.batch_id is None:
            return
        batch = next(
            item
            for item in self.store.batches()
            if item.identifier == snapshot.request.batch_id
        )
        if (
            batch.requires_replacement
            and self.store.publication("replace:" + batch.identifier) is None
        ):
            raise ValueError(
                "Repair preparation was interrupted. "
                "Discard this batch and prepare the repair again."
            )

    def start_pending(self, identifiers: tuple[str, ...]) -> None:
        with self._lock:
            for identifier in identifiers:
                entry = self._entries[identifier]
                self._check_prepared(entry.snapshot)
                if entry.future is None:
                    self._submit(entry)

    def complete_batch(
        self, batch_id: str, cancel: CancellationToken
    ) -> tuple[Path, ...]:
        return self.completion.finish(cancel, batch_id)

    def cancel(self, identifiers: tuple[str, ...] | None = None) -> None:
        with self._lock:
            selected = {
                key
                for key in self._entries
                if identifiers is None or key in identifiers
            }
            albums = {
                self._entries[key].snapshot.request.batch_id
                for key in selected
                if self._entries[key].snapshot.request.preset.replay_gain
                == GainMode.ALBUM
            } - {None}
            for identifier, entry in self._entries.items():
                if identifier in selected or entry.snapshot.request.batch_id in albums:
                    entry.cancel.cancel()
                    if (
                        not self._closing
                        and entry.snapshot.status == EncodingStatus.WAITING_ALBUM
                    ):
                        self._change(
                            entry,
                            EncodingStatus.CANCELLED,
                            error="Album publication cancelled; resume when ready",
                        )

    def wait(
        self, identifiers: tuple[str, ...], cancel: CancellationToken
    ) -> tuple[EncodingSnapshot, ...]:
        # Cancelling stops the tasks; this still waits for them to settle.
        def settled() -> bool:
            if cancel.cancelled:
                self.cancel(identifiers)
            with self._lock:
                futures = [self._entries[i].future for i in identifiers]
            return (
                all(f is None or f.done() for f in futures)
                and not self.maintenance.busy
            )

        wait_until(settled, cancel, self._changed)
        return self.snapshots(identifiers)

    def retry(self, identifier: str, *, accept_encoder_change: bool = False) -> None:
        self._check_open()
        with self._lock:
            entry = self._entries[identifier]
            self._check_prepared(entry.snapshot)
            if entry.snapshot.in_extraction:
                raise ValueError("Wait for extraction to finish before retrying")
            if entry.snapshot.status not in TERMINAL or (
                entry.snapshot.status == EncodingStatus.COMPLETE
                and not entry.snapshot.error
            ):
                raise ValueError(
                    "Only interrupted or unsuccessful encodings can be resumed"
                )
            if entry.future is not None and not entry.future.done():
                raise ValueError("Wait for encoder cleanup before resuming")
            if accept_encoder_change:
                identity = adapter_for(entry.snapshot.request.preset).resolve(
                    entry.snapshot.request.preset, CancellationToken()
                )
                entry.snapshot = replace(
                    entry.snapshot,
                    request=replace(entry.snapshot.request, identity=identity),
                )
            entry.cancel = CancellationToken()
            entry.snapshot = replace(
                entry.snapshot,
                status=EncodingStatus.QUEUED,
                error="",
                done_frames=0,
                attempts=entry.snapshot.attempts + 1,
            )
            self.store.update(entry.snapshot, request_changed=accept_encoder_change)
            self._submit(entry)

    def discard(self, identifier: str) -> None:
        with self._lock:
            snapshot = self._entries[identifier].snapshot
            batch = next(
                (
                    item
                    for item in self.store.batches()
                    if item.identifier == snapshot.request.batch_id
                ),
                None,
            )
            if batch is not None and (
                batch.requires_replacement
                or snapshot.request.preset.replay_gain == GainMode.ALBUM
            ):
                self.discard_batch(batch.identifier)
            else:
                self._discard_one(identifier)
            self.store.prune_deleted()

    def _discard_one(self, identifier: str) -> None:
        with self._lock:
            entry = self._entries[identifier]
            if entry.snapshot.in_extraction:
                raise ValueError("Wait for extraction to finish before removing tasks")
            if entry.future is not None and not entry.future.done():
                raise ValueError("Cancel and wait before removing a task")
            source = entry.snapshot.request.source.path
            self.runner.validate_cleanup(identifier)
            if isinstance(entry.snapshot.request.source, PcmInput):
                self._validate_release(source, deliberate=True, excluding=identifier)

            self.runner.cleanup(identifier)
            if isinstance(entry.snapshot.request.source, PcmInput):
                self._release(source, deliberate=True, excluding=identifier)
            self.store.remove(identifier)
            del self._entries[identifier]
            try:
                self._record(diagnostic_directory(entry.snapshot.request))
            except OSError:
                logging.getLogger(__name__).warning(
                    "Encoding diagnostic refresh failed", exc_info=True
                )

    def finish_extraction(self, identifiers: tuple[str, ...]) -> None:
        with self._lock:
            for identifier in identifiers:
                entry = self._entries[identifier]
                entry.snapshot = replace(entry.snapshot, in_extraction=False)
                self.store.update(entry.snapshot)
                if entry.snapshot.request.batch_id:
                    self.store.finish_batch(entry.snapshot.request.batch_id)

    def suspend(self) -> None:
        self.maintenance.cancel.cancel()
        self._closing = True
        self.cancel()

    def close(self) -> None:
        if self._closed:
            return
        self.suspend()
        self._pool.shutdown(wait=True)
        self.store.close()
        self._closed = True

    def _change(
        self, entry: _Entry, status: str, done: int = 0, error: str = ""
    ) -> None:
        with self._lock:
            previous = entry.snapshot
            entry.snapshot = replace(
                previous, status=EncodingStatus(status), done_frames=done, error=error
            )
            if previous.status != entry.snapshot.status or error:
                self.store.update(entry.snapshot)

    def _run(self, entry: _Entry) -> None:
        request = entry.snapshot.request
        try:

            def resumed() -> bool:
                entry.cancel.check()
                return not self.paused

            wait_until(resumed, entry.cancel, self._changed)
            published = self.runner.run(
                entry.snapshot,
                entry.cancel,
                lambda state, done: self._change(entry, state, done),
            )
            if not published:
                entry.cancel.check()
            with self._lock:
                entry.snapshot = replace(
                    entry.snapshot,
                    validation=self.store.validation(entry.snapshot.identifier),
                    loudness=self.store.loudness(entry.snapshot.identifier),
                )
            self._change(
                entry,
                EncodingStatus.COMPLETE if published else EncodingStatus.WAITING_ALBUM,
                request.source.digest.frames,
            )
        except JobCancelled:
            status = (
                EncodingStatus.INTERRUPTED
                if self._closing
                else EncodingStatus.CANCELLED
            )
            self._change(entry, status, error="Source retained; resume when ready")
        except EncoderChanged as error:
            self._change(entry, EncodingStatus.ENCODER_CHANGED, error=str(error))
        except FileNotFoundError as error:
            self._change(entry, EncodingStatus.UNAVAILABLE, error=str(error))
        except Exception as error:
            self._change(entry, EncodingStatus.FAILED, error=str(error))
        finally:
            try:
                self.completion.finish(entry.cancel, request.batch_id)
                self._refresh_album_outputs(request.batch_id)
                self._release(request.source.path)
                with self._lock:
                    self._record(diagnostic_directory(request))
                    if (
                        entry.snapshot.status == EncodingStatus.COMPLETE
                        and not entry.snapshot.error
                    ):
                        self.store.settle(entry.snapshot.identifier)
                if request.batch_id:
                    self.maintenance.finish(request.batch_id)
            except Exception as error:
                if isinstance(error, InvalidDependency):
                    self._invalidate_dependency(error)
                self._change(
                    entry,
                    entry.snapshot.status,
                    entry.snapshot.done_frames,
                    entry.snapshot.error + f" Completion needs attention: {error}",
                )

    def _refresh_album_outputs(self, batch_id: str | None) -> None:
        if batch_id is None:
            return
        with self._lock:
            for saved in self.store.tasks():
                if saved.request.batch_id != batch_id:
                    continue
                entry = self._entries.get(saved.identifier)
                if entry is None or saved.status != EncodingStatus.COMPLETE:
                    continue
                if entry.snapshot.status != EncodingStatus.WAITING_ALBUM:
                    continue
                entry.snapshot = saved
                self.runner.cleanup(saved.identifier)
                self._release(saved.request.source.path)
                self.store.settle(saved.identifier)

    def _invalidate_dependency(self, error: InvalidDependency) -> None:
        with self._lock:
            if error.identifier not in self._entries:
                saved = next(
                    item
                    for item in self.store.tasks(include_hidden=True)
                    if item.identifier == error.identifier
                )
                self.store.show(error.identifier)
                self._entries[error.identifier] = _Entry(saved, CancellationToken())
            entry = self._entries[error.identifier]
            self._change(entry, EncodingStatus.FAILED, error=str(error))

    def _release(
        self, source: Path, *, deliberate: bool = False, excluding: str | None = None
    ) -> None:
        if self._validate_release(source, deliberate=deliberate, excluding=excluding):
            self.pcm_files.discard(source, deliberate=deliberate)

    def _validate_release(
        self, source: Path, *, deliberate: bool = False, excluding: str | None = None
    ) -> bool:
        with self._lock:
            consumers = tuple(
                e.snapshot
                for key, e in self._entries.items()
                if e.snapshot.request.source.path == source and key != excluding
            )
        ready = all(
            item.status == EncodingStatus.COMPLETE and not item.error
            for item in consumers
        )
        if any(isinstance(item.request.source, AudioFileInput) for item in consumers):
            return False
        if not ready:
            return False
        if not deliberate:
            for item in consumers:
                self.publications.validate_task(item, CancellationToken())
        self.pcm_files.validate_discard(source, deliberate=deliberate)
        return True

    def _record(self, directory: Path | None) -> None:
        if directory is None or not directory.is_dir():
            return
        records = []
        conversions = []
        # Receipts describe the batch, including tasks hidden from the queue UI.
        # Hidden dependencies remain durable until the batch is fully removed;
        # the final receipt is written before that private history is pruned.
        for saved in self.store.tasks(include_hidden=True):
            entry = self._entries.get(saved.identifier)
            snapshot = entry.snapshot if entry is not None else saved
            if diagnostic_directory(snapshot.request) != directory:
                continue
            if isinstance(snapshot.request.source, AudioFileInput):
                conversions.append(snapshot)
            records.append(task_document(snapshot))
        if not directory.is_dir():
            return
        temporary = directory / ".encoding.json.tmp"
        temporary.write_text(
            json.dumps(
                {**report_header("encoding"), "tasks": records}, default=str, indent=2
            ),
            encoding="utf-8",
        )
        temporary.replace(directory / "encoding.json")
        if conversions:
            write_conversion_report(directory, tuple(conversions))
