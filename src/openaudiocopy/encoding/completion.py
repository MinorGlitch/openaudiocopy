"""Persisted CUE dependencies; completion survives the producer and the process."""

import tempfile
from pathlib import Path
from threading import RLock

from openaudiocopy.core.control import CancellationToken

from .model import EncodingStatus
from .publication import Publications
from .replacement import ReplacementJournal
from .store import JobStore


class BatchCompletion:
    def __init__(self, store: JobStore, publications: Publications) -> None:
        self.store, self.publications = store, publications
        self.replacements = ReplacementJournal(store)
        self._lock = RLock()

    def finish(
        self,
        cancel: CancellationToken,
        batch_id: str | None = None,
    ) -> tuple[Path, ...]:
        with self._lock:
            return self._finish(cancel, batch_id)

    def _finish(
        self, cancel: CancellationToken, batch_id: str | None
    ) -> tuple[Path, ...]:
        if batch_id is not None:
            replacement = self.store.publication("replace:" + batch_id)
            if replacement and replacement["complete"]:
                return self.paths(batch_id)
        snapshots = self.store.tasks(include_hidden=True)
        complete = {
            item.request.destination
            for item in snapshots
            if item.status == EncodingStatus.COMPLETE
        }
        paths = []
        for batch in self.store.batches():
            if batch_id != batch.identifier:
                continue
            for index, cue in enumerate(batch.cues):
                identifier = f"cue:{batch.identifier}:{index}"
                if not set(cue.required_outputs) <= complete:
                    continue
                for snapshot in snapshots:
                    if snapshot.request.destination in cue.required_outputs:
                        self.publications.validate_task(snapshot, cancel)
                if not self.publications.prepared(identifier):
                    cue.destination.parent.mkdir(parents=True, exist_ok=True)
                    work = Path(
                        tempfile.mkdtemp(prefix=".cue-", dir=cue.destination.parent)
                    )
                    staged = work / cue.destination.name
                    staged.write_text(cue.content, encoding="utf-8", newline="")
                    self.publications.prepare(
                        identifier, ((staged, cue.destination),), cancel
                    )
                paths.extend(self.publications.finish(identifier, cancel))
            members = tuple(
                item for item in snapshots if item.request.batch_id == batch.identifier
            )
            files = {item.request.source_filename for item in members}
            if files == set(batch.expected_files) and all(
                item.status == EncodingStatus.COMPLETE for item in members
            ):
                for snapshot in members:
                    self.publications.validate_task(snapshot, cancel)
                self.replacements.finish(batch.identifier, cancel)
        return tuple(paths)

    def paths(self, batch_id: str) -> tuple[Path, ...]:
        paths = []
        for batch in self.store.batches():
            if batch.identifier != batch_id:
                continue
            for index, cue in enumerate(batch.cues):
                document = self.store.publication(f"cue:{batch_id}:{index}")
                if document is not None and document["complete"]:
                    paths.append(cue.destination)
        return tuple(paths)
