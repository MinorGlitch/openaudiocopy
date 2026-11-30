"""Private SQLite extraction catalog with atomic task records and an instance lock."""

from datetime import UTC, datetime
from pathlib import Path
from threading import RLock

from openaudiocopy.persistence.locking import FileLock
from openaudiocopy.persistence.records import RecordCodec
from openaudiocopy.persistence.schema import open_database

from .model import ExtractionTask, TaskStatus, UnreadableExtraction

_CODEC = RecordCodec(ExtractionTask)

# The columns beside the record describe a task without decoding it, so one
# that this version cannot read can still be listed and removed.
_SCHEMA = (
    "CREATE TABLE extractions ("
    "id TEXT PRIMARY KEY, status TEXT NOT NULL, format TEXT NOT NULL, "
    "title TEXT NOT NULL, working TEXT NOT NULL, device TEXT NOT NULL, "
    "inode TEXT NOT NULL, publication TEXT, saved TEXT NOT NULL, "
    "record TEXT NOT NULL)",
    "CREATE TABLE assets (hash TEXT PRIMARY KEY, data BLOB)",
)

_UNFINISHED = (
    "SELECT id, status, format, title, working, device, inode, publication, "
    "saved, record FROM extractions WHERE status != ? ORDER BY rowid"
)


class ExtractionStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._assets: set[str] = set()
        self._lease = FileLock(path.with_suffix(".lock"))
        try:
            # Where a catalog of another layout went, when one was found.
            self._db, self.set_aside = open_database(path, _SCHEMA)
            path.chmod(0o600)
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
        except BaseException:
            if hasattr(self, "_db"):
                self._db.close()
            self._lease.close()
            raise

    def save(self, task: ExtractionTask) -> None:
        with self._lock:
            try:
                with self._db:
                    record = _CODEC.encode(task, save_asset=self._save_asset)
                    self._db.execute(
                        "INSERT OR REPLACE INTO extractions VALUES "
                        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            task.identifier,
                            task.status.value,
                            _CODEC.fingerprint,
                            task.plan.album.title,
                            str(task.working),
                            str(task.device),
                            str(task.inode),
                            task.publication,
                            datetime.now(UTC).isoformat(timespec="seconds"),
                            record,
                        ),
                    )
            except BaseException:
                # A rolled-back save may have discarded assets remembered as stored.
                self._assets.clear()
                raise

    def load(self, identifier: str) -> ExtractionTask:
        with self._lock:
            row = self._db.execute(
                "SELECT format, record FROM extractions WHERE id=?", (identifier,)
            ).fetchone()
            if row is None:
                raise ValueError("Saved extraction is unavailable")
            task = self._restore(*row)
            if task is None:
                raise ValueError("This version cannot read the saved extraction")
            return task

    def _save_asset(self, digest: str, data: bytes) -> None:
        if digest in self._assets:
            return
        self._db.execute("INSERT OR IGNORE INTO assets VALUES (?, ?)", (digest, data))
        self._assets.add(digest)

    def _load_asset(self, digest: str) -> bytes:
        row = self._db.execute(
            "SELECT data FROM assets WHERE hash=?", (digest,)
        ).fetchone()
        if row is None:
            raise ValueError("Saved extraction asset is missing")
        return bytes(row[0])

    def _restore(self, record_format: str, record: str) -> ExtractionTask | None:
        """Decode a record, or return None when this version cannot read it."""
        if record_format != _CODEC.fingerprint:
            return None
        try:
            return _CODEC.decode(record, ExtractionTask, self._load_asset)
        except ValueError:
            return None

    def has_pending(self) -> bool:
        with self._lock:
            return (
                self._db.execute(
                    "SELECT 1 FROM extractions WHERE status != ? LIMIT 1",
                    (TaskStatus.COMPLETE.value,),
                ).fetchone()
                is not None
            )

    def pending(self) -> tuple[ExtractionTask, ...]:
        """Return the unfinished extractions this version can read."""
        with self._lock:
            rows = self._db.execute(_UNFINISHED, (TaskStatus.COMPLETE.value,))
            tasks = (self._restore(row[2], row[9]) for row in rows.fetchall())
            return tuple(task for task in tasks if task is not None)

    def unreadable(self) -> tuple[UnreadableExtraction, ...]:
        """Return the unfinished extractions this version cannot read."""
        with self._lock:
            rows = self._db.execute(_UNFINISHED, (TaskStatus.COMPLETE.value,))
            return tuple(
                UnreadableExtraction(
                    identifier=identifier,
                    title=title,
                    status=status,
                    working=Path(working),
                    device=int(device),
                    inode=int(inode),
                    publication=publication,
                    saved=datetime.fromisoformat(saved),
                )
                for (
                    identifier,
                    status,
                    record_format,
                    title,
                    working,
                    device,
                    inode,
                    publication,
                    saved,
                    record,
                ) in rows.fetchall()
                if self._restore(record_format, record) is None
            )

    def remove(self, identifier: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM extractions WHERE id=?", (identifier,))

    def close(self) -> None:
        with self._lock:
            self._db.close()
            self._lease.close()
