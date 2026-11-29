"""Private SQLite extraction catalog with atomic checkpoints and an instance lock."""

import hashlib
import json
import sqlite3
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from operator import is_
from pathlib import Path
from threading import RLock

from openaudiocopy.core.extraction.saved_audio import (
    SavedAudio,
    SavedReadAttempt,
    SavedReadBlock,
    SavedReadWork,
)
from openaudiocopy.core.jobs.model import JobResult
from openaudiocopy.core.models.recovery import ReconstructedSpan
from openaudiocopy.persistence.locking import FileLock
from openaudiocopy.persistence.records import RecordCodec
from openaudiocopy.persistence.schema import initialize_schema

from .model import ExtractionTask, TaskStatus

_CODEC = RecordCodec(ExtractionTask)

_SCHEMA = (
    "CREATE TABLE extractions "
    "(id TEXT PRIMARY KEY, status TEXT NOT NULL, record TEXT NOT NULL)",
    "CREATE TABLE audio_records "
    "(job TEXT, key TEXT, record TEXT, PRIMARY KEY(job, key))",
    "CREATE TABLE assets (hash TEXT PRIMARY KEY, data BLOB)",
)


@dataclass(frozen=True, slots=True)
class SourceSequence:
    values: tuple[object, ...]
    digest: str
    records: frozenset[str]


@dataclass(frozen=True, slots=True)
class SavedAttemptReport:
    result: JobResult
    digest: str
    references: frozenset[str]


def _compact_result(result: JobResult | None) -> JobResult | None:
    if result is None or result.saved_audio is None:
        return result
    return replace(
        result, saved_audio=replace(result.saved_audio, blocks=(), attempts=(), work=())
    )


class ExtractionStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._audio: dict[str, SavedAudio] = {}
        self._assets: set[str] = set()
        self._source_records: OrderedDict[int, tuple[ReconstructedSpan, str, bytes]] = (
            OrderedDict()
        )
        self._source_sequences: deque[SourceSequence] = deque(maxlen=8)
        self._attempt_reports: dict[int, SavedAttemptReport] = {}
        self._report_location: tuple[str, Path] | None = None
        self._stored_sources: dict[str, set[str]] = {}
        self._lease = FileLock(path.with_suffix(".lock"))
        try:
            self._db = sqlite3.connect(path, check_same_thread=False)
            initialize_schema(self._db, _SCHEMA)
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
                self._save(task)
            except BaseException:
                self._audio.pop(task.identifier, None)
                self._assets.clear()
                self._attempt_reports.clear()
                self._source_records.clear()
                self._source_sequences.clear()
                self._stored_sources.pop(task.identifier, None)
                raise

    def _save(self, task: ExtractionTask) -> None:
        with self._lock, self._db:
            audio = task.saved
            if audio is not None:
                old = self._audio.get(task.identifier)
                self._sync_audio(
                    task.identifier,
                    "SavedReadBlock",
                    audio.blocks,
                    old.blocks if old else None,
                )
                self._sync_audio(
                    task.identifier,
                    "SavedReadAttempt",
                    audio.attempts,
                    old.attempts if old else None,
                )
                self._sync_audio(
                    task.identifier,
                    "SavedReadWork",
                    audio.work,
                    old.work if old else None,
                )
                self._audio[task.identifier] = audio
                task = replace(
                    task, saved=replace(audio, blocks=(), attempts=(), work=())
                )
            else:
                self._audio.pop(task.identifier, None)
                self._db.execute(
                    "DELETE FROM audio_records WHERE job=? AND key NOT LIKE 'Source:%'",
                    (task.identifier,),
                )
            task = replace(
                task,
                current=_compact_result(task.current),
                publication_result=_compact_result(task.publication_result),
                previous=replace(task.previous, saved_audio=None)
                if task.previous
                else None,
                result=_compact_result(task.result),
            )
            stored = self._stored_sources.get(task.identifier)
            if stored is None:
                stored = {
                    key.removeprefix("Source:")
                    for (key,) in self._db.execute(
                        "SELECT key FROM audio_records "
                        "WHERE job=? AND key LIKE 'Source:%'",
                        (task.identifier,),
                    )
                }
            used: set[str] = set()
            record = self._encode_checkpoint(task, stored, used)
            self._db.execute(
                "INSERT OR REPLACE INTO extractions VALUES (?, ?, ?)",
                (task.identifier, task.status.value, record),
            )
            self._db.executemany(
                "DELETE FROM audio_records WHERE job=? AND key=?",
                ((task.identifier, "Source:" + digest) for digest in stored - used),
            )
            self._stored_sources[task.identifier] = used

    def _encode_checkpoint(
        self, task: ExtractionTask, stored: set[str], used: set[str]
    ) -> str:
        # Keep only the immutable earlier reports referenced by this checkpoint.
        # Relative report paths are encoded against the current working directory.
        reports: dict[int, SavedAttemptReport] = {}
        try:
            location = task.identifier, Path.cwd()
        except OSError:
            location = None
        previous_reports = (
            self._attempt_reports
            if location is not None and location == self._report_location
            else {}
        )

        def encode_attempt(value: JobResult) -> SavedAttemptReport:
            nested: set[str] = set()
            encoded = _CODEC.encode(
                value,
                save_asset=self._save_asset,
                save_records=lambda parts: save_records(parts, nested),
            ).encode("utf-8")
            digest = hashlib.sha256(encoded).hexdigest()
            self._save_source(task.identifier, digest, encoded, stored)
            nested.add(digest)
            return SavedAttemptReport(value, digest, frozenset(nested))

        def save_records(
            values: tuple[object, ...], references: set[str]
        ) -> str | None:
            # The final catalog keeps its reports inline and releases temporary
            # checkpoint rows. Referenced reconstruction evidence is still retained.
            if (
                not values
                or type(values[0]) is not JobResult
                or task.status is TaskStatus.COMPLETE
            ):
                return self._save_records(task.identifier, values, stored, references)
            if not all(type(value) is JobResult for value in values):
                return None

            items = []
            for value in values:
                assert isinstance(value, JobResult)
                cached = reports.get(id(value)) or previous_reports.get(id(value))
                if (
                    cached is None
                    or cached.result is not value
                    or not cached.references <= stored
                ):
                    cached = encode_attempt(value)
                reports[id(value)] = cached
                references.update(cached.references)
                items.append({"records": cached.digest})

            digest = self._save_references(task.identifier, items, stored)
            references.add(digest)
            return digest

        record = _CODEC.encode(
            task,
            save_asset=self._save_asset,
            save_records=lambda values: save_records(values, used),
        )
        self._attempt_reports = reports
        self._report_location = location
        return record

    def _sync_audio(
        self,
        identifier: str,
        kind: str,
        current: tuple[SavedReadBlock | SavedReadAttempt | SavedReadWork, ...],
        previous: tuple[SavedReadBlock | SavedReadAttempt | SavedReadWork, ...] | None,
    ) -> None:
        if current is previous:
            return

        def key(item: SavedReadBlock | SavedReadAttempt | SavedReadWork) -> str:
            if isinstance(item, SavedReadWork):
                source = item.work.source
            else:
                source = item.source
            return f"{kind}:{item.kind}:{item.track}:{source.start}:{source.end}"

        # Clean reading appends one accepted block. Do not walk and serialize all
        # earlier blocks for every command in a long album.
        if previous is not None and current[: len(previous)] == previous:
            removed: set[str] = set()
            added = current[len(previous) :]
        else:
            old_keys = (
                {key(item) for item in previous}
                if previous is not None
                else {
                    row[0]
                    for row in self._db.execute(
                        "SELECT key FROM audio_records WHERE job=? AND key LIKE ?",
                        (identifier, kind + ":%"),
                    )
                }
            )
            removed = old_keys - {key(item) for item in current}
            old_records = {key(item): item for item in previous or ()}
            added = tuple(
                item for item in current if old_records.get(key(item)) != item
            )
        self._db.executemany(
            "DELETE FROM audio_records WHERE job=? AND key=?",
            ((identifier, name) for name in removed),
        )
        self._db.executemany(
            "INSERT OR REPLACE INTO audio_records VALUES (?, ?, ?)",
            ((identifier, key(item), _CODEC.encode(item)) for item in added),
        )

    def load(self, identifier: str) -> ExtractionTask:
        with self._lock:
            row = self._db.execute(
                "SELECT record FROM extractions WHERE id=?", (identifier,)
            ).fetchone()
            if row is None:
                raise ValueError("Saved extraction is unavailable")
            return self._restore(identifier, row[0])

    def _save_asset(self, digest: str, data: bytes) -> None:
        if digest in self._assets:
            return
        self._db.execute("INSERT OR IGNORE INTO assets VALUES (?, ?)", (digest, data))
        self._assets.add(digest)

    def _save_records(
        self,
        identifier: str,
        values: tuple[object, ...],
        stored: set[str],
        used: set[str],
    ) -> str | None:
        """Write source evidence once; checkpoints retain only its hash references."""
        if not values or not isinstance(values[0], ReconstructedSpan):
            return None
        for previous in self._source_sequences:
            # A new progress report can wrap the same immutable spans in a new
            # tuple. Comparing rebuilt but distinct spans recursively can walk
            # every acquisition in several earlier reports at each checkpoint.
            same_spans = values is previous.values or (
                len(values) == len(previous.values)
                and all(map(is_, values, previous.values, strict=True))
            )
            if same_spans and previous.records <= stored:
                used.update(previous.records)
                return previous.digest

        if not all(isinstance(item, ReconstructedSpan) for item in values):
            return None
        references = []
        records = set()
        for item in values:
            assert isinstance(item, ReconstructedSpan)
            cached = self._source_records.get(id(item))
            if cached is not None and cached[0] is item:
                digest = cached[1]
                encoded = cached[2]
                self._source_records.move_to_end(id(item))
            else:
                encoded = _CODEC.encode(item).encode("utf-8")
                digest = hashlib.sha256(encoded).hexdigest()
                self._source_records[id(item)] = (item, digest, encoded)
                if len(self._source_records) > 8192:
                    self._source_records.popitem(last=False)
            self._save_source(identifier, digest, encoded, stored)
            records.add(digest)
            references.append({"records": digest})

        digest = self._save_references(identifier, references, stored)
        records.add(digest)
        used.update(records)
        self._source_sequences.append(
            SourceSequence(values, digest, frozenset(records))
        )
        return digest

    def _save_references(
        self, identifier: str, references: list[dict[str, str]], stored: set[str]
    ) -> str:
        encoded = json.dumps(references, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()
        self._save_source(identifier, digest, encoded, stored)
        return digest

    def _save_source(
        self, identifier: str, digest: str, data: bytes, stored: set[str]
    ) -> None:
        if digest not in stored:
            self._db.execute(
                "INSERT OR REPLACE INTO audio_records VALUES (?, ?, ?)",
                (identifier, "Source:" + digest, data.decode("utf-8")),
            )
            stored.add(digest)

    def _load_asset(self, identifier: str, digest: str) -> bytes:
        source = self._db.execute(
            "SELECT record FROM audio_records WHERE job=? AND key=?",
            (identifier, "Source:" + digest),
        ).fetchone()
        if source is not None:
            return source[0].encode("utf-8")
        row = self._db.execute(
            "SELECT data FROM assets WHERE hash=?", (digest,)
        ).fetchone()
        if row is None:
            raise ValueError("Saved extraction asset is missing")
        return bytes(row[0])

    def _restore(self, identifier: str, text: str) -> ExtractionTask:
        task = _CODEC.decode(
            text,
            ExtractionTask,
            lambda digest: self._load_asset(identifier, digest),
            shared_record_type=ReconstructedSpan,
        )
        if task.saved is None:
            return task
        rows = self._db.execute(
            "SELECT key, record FROM audio_records "
            "WHERE job=? AND key NOT LIKE 'Source:%'",
            (task.identifier,),
        ).fetchall()
        blocks = tuple(
            _CODEC.decode(text, SavedReadBlock)
            for key, text in rows
            if key.startswith("SavedReadBlock:")
        )
        attempts = tuple(
            _CODEC.decode(text, SavedReadAttempt)
            for key, text in rows
            if key.startswith("SavedReadAttempt:")
        )
        work = tuple(
            _CODEC.decode(text, SavedReadWork)
            for key, text in rows
            if key.startswith("SavedReadWork:")
        )
        audio = replace(task.saved, blocks=blocks, attempts=attempts, work=work)
        return replace(
            task,
            saved=audio,
            current=replace(task.current, saved_audio=audio)
            if task.current is not None and task.current.saved_audio is not None
            else task.current,
            publication_result=replace(task.publication_result, saved_audio=audio)
            if task.publication_result is not None
            and task.publication_result.saved_audio is not None
            else task.publication_result,
            result=replace(task.result, saved_audio=audio)
            if task.result is not None and task.result.saved_audio is not None
            else task.result,
        )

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
        with self._lock:
            rows = self._db.execute(
                "SELECT id, record FROM extractions WHERE status != ? ORDER BY rowid",
                (TaskStatus.COMPLETE.value,),
            ).fetchall()
            return tuple(
                self._restore(identifier, record) for identifier, record in rows
            )

    def remove(self, identifier: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM extractions WHERE id=?", (identifier,))
            self._db.execute("DELETE FROM audio_records WHERE job=?", (identifier,))
            self._audio.pop(identifier, None)
            self._stored_sources.pop(identifier, None)
            if self._report_location and self._report_location[0] == identifier:
                self._attempt_reports.clear()

    def close(self) -> None:
        with self._lock:
            self._attempt_reports.clear()
            self._db.close()
            self._lease.close()
