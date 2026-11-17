"""Bounded sequential provider requests; accepted changes use the ordinary review."""

from collections.abc import Callable, Mapping

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.external.http import TransportError
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.library.lookups import LookupStore, SavedLookup
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.persistence.locking import FileLock

from .library_layout import lookup_layout
from .metadata import MetadataService


def run_lookups(
    store: LookupStore,
    services: Mapping[str, MetadataService],
    cancel: CancellationToken,
    progress: Callable[[str], None],
    *,
    mode: FetchMode,
) -> int:
    lock = FileLock(store.library.path.with_suffix(".metadata.lock"))
    completed = 0
    try:
        while True:
            cancel.check()
            job = store.next_pending()
            if job is None:
                return completed
            progress(f"Looking up {job.artist} — {job.title}")
            try:
                current = store.library.get(job.disc_id)
                if current.content_hash != job.expected_hash:
                    raise ValueError(
                        "Disc information changed. "
                        "Select it in the library and look it up again."
                    )
                service = services.get(job.provider)
                if service is None:
                    raise ValueError("This provider is unavailable")
                result = service.lookup(
                    lookup_layout(current), current, cancel, mode=mode
                )
                cancel.check()
                store.finish(job, result)
            except JobCancelled:
                raise
            except TransportError:
                message = (
                    "No saved response is available offline."
                    if mode == FetchMode.OFFLINE
                    else "The provider is unavailable. Try again later."
                )
                store.finish(job, None, message)
            except (ValueError, OSError, KeyError) as error:
                store.finish(job, None, str(error))
            completed += 1
            progress(f"{completed} lookup(s) finished")
    finally:
        lock.close()


class ReviewedMetadataService(MetadataService):
    """Commit reviewed metadata only while its saved disc remains unchanged."""

    def __init__(
        self, service: MetadataService, store: LookupStore, job: SavedLookup
    ) -> None:
        super().__init__(service.library_path, service.provider)
        self.store, self.job = store, job

    def save(self, record: DiscRecord, cancel: CancellationToken) -> DiscRecord:
        return self.store.apply(self.job, record, cancel)
