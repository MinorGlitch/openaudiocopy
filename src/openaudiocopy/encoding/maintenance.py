"""Recover pending cleanup independently of settled encoding attempts."""

from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from threading import RLock

from openaudiocopy.core.control import CancellationToken, ChangeSignal
from openaudiocopy.outputs.replacement import ReplacementJournal

from .store import JobStore


class QueueMaintenance:
    def __init__(
        self,
        store: JobStore,
        replacements: ReplacementJournal,
        settled: ChangeSignal,
    ) -> None:
        self.store, self.replacements = store, replacements
        self._settled = settled
        self.cancel = CancellationToken()
        self._lock = RLock()
        self._future: Future[None] | None = None

    @property
    def busy(self) -> bool:
        return self._future is not None and not self._future.done()

    def pending(self) -> tuple[tuple[str, Path, str], ...]:
        return tuple(
            (identifier, Path(document["staging"]), document.get("cleanup_error", ""))
            for identifier, document in self.store.pending_cleanup()
            if self.store.batch_settled(identifier)
        )

    def start(self, pool: ThreadPoolExecutor) -> None:
        if not self.busy and self.pending():
            self.cancel = CancellationToken()
            self._future = pool.submit(self._run)
            self._future.add_done_callback(lambda _: self._settled.notify())

    def _run(self) -> None:
        for identifier, _path, _error in self.pending():
            if self.cancel.cancelled:
                return
            self.finish(identifier)

    def finish(self, identifier: str) -> None:
        with self._lock:
            try:
                self.replacements.cleanup(identifier, self.cancel)
            except Exception as error:
                document = self.store.publication("replace:" + identifier)
                if document is not None:
                    document["cleanup_error"] = str(error)
                    self.store.save_publication("replace:" + identifier, document)
