"""Keep the loaded CD's library entry the same as its CD information.

Every change to the loaded CD's information is saved to its library entry: the
album fields, track titles, artists and composers, extended information,
lyrics, numbering and cover, whichever window or command changed them. The
information is compared with what was last loaded or saved a moment after a
change, so no editing path is missed, and written in the background. A CD
nobody entered information for gets no entry. Before another disc is loaded,
and when OpenAudioCopy closes, a pending change is saved first.
"""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.ui.state import Disc

# How often the loaded CD's information is compared with its saved entry.
CHECK_INTERVAL_MS = 1000
# Album fields a user enters. Numbering read from the disc does not count.
ENTERED_FIELDS = (
    "title",
    "artist",
    "performer",
    "conductor",
    "ensemble",
    "publisher",
    "year",
    "genre",
    "composer",
    "comment",
    "extended",
    "disc_number",
    "disc_count",
)


def has_information(record: DiscRecord) -> bool:
    """Whether anyone entered information for the CD, as opposed to OAC's
    placeholders for a CD without it."""
    metadata = record.metadata
    if any(getattr(metadata, name) not in (None, "") for name in ENTERED_FIELDS):
        return True
    if record.artwork:
        return True
    return any(
        track.title not in ("", f"Track {track.number:02d}")
        or track.artist
        or track.composer
        or track.extended
        for track in record.tracks
    )


class LibrarySync(QObject):
    # Emitted from the library thread; delivered on the window's thread.
    saved = Signal(object, object)
    failed = Signal(object, str)

    def __init__(
        self,
        disc: Callable[[], Disc],
        record: Callable[[Disc], DiscRecord | None],
        library: Callable[[], Path],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._disc = disc
        self._record = record
        self._library = library
        # The information as last loaded or saved, by content hash.
        self._baseline: str | None = None
        # A save that failed is not tried again until the information changes.
        self._failed: str | None = None
        # The discs whose saves were submitted and have not reported back yet.
        self._writing: list[Disc] = []
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="library-sync")
        self._timer = QTimer(self)
        self._timer.setInterval(CHECK_INTERVAL_MS)

        self._timer.timeout.connect(self.check)
        self.saved.connect(self._saved)
        self.failed.connect(self._failure)

        self._timer.start()

    def reset(self) -> None:
        """The loaded CD's information is what its entry holds, or the CD was
        just loaded: nothing to save until it changes.

        A save of this CD still being written holds older information and
        replaces the entry when it finishes, so the current information is
        saved again after it.
        """
        record = self._current()
        self._baseline = record.content_hash if record is not None else None
        self._failed = None

        if self._is_writing(self._disc()):
            self._baseline = None
            self.check()

    def check(self) -> None:
        """Save the loaded CD's information when it differs from its entry."""
        disc = self._disc()
        record = self._current()
        if record is None:
            return
        content = record.content_hash
        if content in (self._baseline, self._failed):
            return
        # A CD without entered information gets no entry; one with an entry
        # follows it, cleared information included.
        if disc.library_id is None and not has_information(record):
            return

        self._baseline = content
        self._writing.append(disc)
        path = self._library()
        future = self._worker.submit(
            lambda: Library(path).save_metadata(record, CancellationToken())
        )

        def done(finished: Future[DiscRecord]) -> None:
            error = finished.exception()
            if error is None:
                self.saved.emit(disc, finished.result())
            else:
                self.failed.emit(disc, str(error))

        future.add_done_callback(done)

    def shutdown(self) -> None:
        """Save a pending change and wait for the library write."""
        self._timer.stop()
        self.check()
        self._worker.shutdown(wait=True)

    def _current(self) -> DiscRecord | None:
        disc = self._disc()
        if not disc.tracks:
            return None
        try:
            return self._record(disc)
        except KeyError, ValueError, IndexError:
            # A disc whose layout and tracks disagree is not saved.
            return None

    def _is_writing(self, disc: Disc) -> bool:
        return any(writing is disc for writing in self._writing)

    def _written(self, disc: Disc) -> None:
        index = next(i for i, writing in enumerate(self._writing) if writing is disc)
        del self._writing[index]

    def _saved(self, disc: Disc, record: DiscRecord) -> None:
        self._written(disc)
        # Later saves of this disc update the same entry.
        if self._disc() is disc and disc.library_id is None:
            disc.library_id = record.identifier

    def _failure(self, disc: Disc, _error: str) -> None:
        self._written(disc)
        if self._disc() is disc:
            self._failed, self._baseline = self._baseline, None
