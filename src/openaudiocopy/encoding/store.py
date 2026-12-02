"""Transactional, application-private encoding state, separate from the CD library."""

import base64
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

from openaudiocopy.core.models.codec import CodecValidation
from openaudiocopy.persistence.locking import FileLock
from openaudiocopy.persistence.records import RecordCodec
from openaudiocopy.persistence.schema import (
    RecordFormat,
    initialize_schema,
    open_database,
)

from .loudness_model import OutputLoudness
from .model import (
    TERMINAL,
    EncodingRequest,
    EncodingSnapshot,
    EncodingStatus,
    OutputLocation,
)
from .playlist import PlaylistDependency, PlaylistMember

_RECORDS = RecordCodec(EncodingRequest, CodecValidation, OutputLoudness, OutputLocation)
# The tables whose rows hold records written by that codec.
_RECORD_FORMAT = RecordFormat(
    fingerprint=_RECORDS.fingerprint,
    tables=("tasks", "attempts", "validations", "loudness", "batches"),
)

_SCHEMA = """
CREATE TABLE loudness (
    task_id TEXT PRIMARY KEY, document TEXT NOT NULL
);
CREATE TABLE validations (
    task_id TEXT PRIMARY KEY, document TEXT NOT NULL
);
CREATE TABLE assets (digest TEXT PRIMARY KEY, data BLOB NOT NULL);
CREATE TABLE batches (
    id TEXT PRIMARY KEY, directory TEXT NOT NULL,
    producer_finished INTEGER NOT NULL DEFAULT 0,
    expected_files TEXT NOT NULL, cues TEXT NOT NULL,
    requires_replacement INTEGER NOT NULL DEFAULT 0, workspace TEXT
);
CREATE TABLE playlists (
    batch_id TEXT PRIMARY KEY, document TEXT NOT NULL
);
CREATE TABLE sources (
    path TEXT PRIMARY KEY, batch_id TEXT, identity TEXT NOT NULL,
    sealed INTEGER NOT NULL DEFAULT 0, cleanup INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE tasks (
    id TEXT PRIMARY KEY, request TEXT NOT NULL, status TEXT NOT NULL,
    done INTEGER NOT NULL,
    error TEXT NOT NULL, attempt INTEGER NOT NULL, producer INTEGER NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0, settled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE attempts (
    task_id TEXT NOT NULL, number INTEGER NOT NULL, identity TEXT NOT NULL,
    status TEXT NOT NULL, error TEXT NOT NULL, PRIMARY KEY (task_id, number)
);
CREATE TABLE publications (id TEXT PRIMARY KEY, document TEXT NOT NULL);
CREATE TABLE working (task_id TEXT PRIMARY KEY, path TEXT NOT NULL,
    device TEXT NOT NULL, inode TEXT NOT NULL);
"""


@dataclass(frozen=True, slots=True)
class CueDependency:
    destination: Path
    # The sheet's file content, already in its text encoding.
    content: bytes
    required_outputs: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class BatchRecord:
    identifier: str
    directory: Path
    expected_files: tuple[str, ...]
    cues: tuple[CueDependency, ...]
    producer_finished: bool = False
    requires_replacement: bool = False
    workspace: OutputLocation | None = None
    playlists: tuple[PlaylistDependency, ...] = ()


class JobStore:
    def __init__(self, path: Path | None = None) -> None:
        self._lock = RLock()
        self._lease = FileLock(path.with_suffix(".lock")) if path else None
        statements = tuple(part.strip() for part in _SCHEMA.split(";") if part.strip())
        # Where a catalog of another layout or record format went, if one was found.
        self.set_aside: Path | None = None
        try:
            if path:
                self._db, self.set_aside = open_database(
                    path, statements, _RECORD_FORMAT
                )
                path.chmod(0o600)
            else:
                self._db = sqlite3.connect(":memory:", check_same_thread=False)
                initialize_schema(self._db, statements)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=FULL")
        except BaseException:
            if hasattr(self, "_db"):
                self._db.close()
            if self._lease:
                self._lease.close()
            raise
        self._assets: dict[str, bytes] = {}
        self._depth = 0

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            outer = self._depth == 0
            self._depth += 1
            try:
                yield
                if outer:
                    self._db.commit()
            except BaseException:
                if outer:
                    self._db.rollback()
                raise
            finally:
                self._depth -= 1

    def _save_asset(self, digest: str, data: bytes) -> None:
        self._db.execute("INSERT OR IGNORE INTO assets VALUES (?, ?)", (digest, data))

    def _load_asset(self, digest: str) -> bytes:
        if digest not in self._assets:
            row = self._db.execute(
                "SELECT data FROM assets WHERE digest=?", (digest,)
            ).fetchone()
            if row is None:
                raise ValueError("Saved encoding artwork is missing")
            self._assets[digest] = bytes(row[0])
        return self._assets[digest]

    def save_validation(self, identifier: str, value: CodecValidation | None) -> None:
        with self.transaction():
            if value is None:
                self._db.execute(
                    "DELETE FROM validations WHERE task_id=?", (identifier,)
                )
            else:
                self._db.execute(
                    "INSERT OR REPLACE INTO validations VALUES (?, ?)",
                    (identifier, _RECORDS.encode(value, self._save_asset)),
                )

    def validation(self, identifier: str) -> CodecValidation | None:
        with self.transaction():
            row = self._db.execute(
                "SELECT document FROM validations WHERE task_id=?", (identifier,)
            ).fetchone()
            return (
                _RECORDS.decode(row[0], CodecValidation, self._load_asset)
                if row
                else None
            )

    def add_tasks(self, snapshots: tuple[EncodingSnapshot, ...]) -> None:
        with self.transaction():
            for snapshot in snapshots:
                self._db.execute(
                    "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0)",
                    (
                        snapshot.identifier,
                        _RECORDS.encode(snapshot.request, self._save_asset),
                        snapshot.status,
                        snapshot.done_frames,
                        snapshot.error,
                        snapshot.attempts,
                        snapshot.in_extraction,
                    ),
                )
                self._attempt(snapshot)

    def save_loudness(self, identifier: str, value: OutputLoudness | None) -> None:
        with self.transaction():
            if value is None:
                self._db.execute("DELETE FROM loudness WHERE task_id=?", (identifier,))
            else:
                self._db.execute(
                    "INSERT OR REPLACE INTO loudness VALUES (?, ?)",
                    (identifier, _RECORDS.encode(value, self._save_asset)),
                )

    def loudness(self, identifier: str) -> OutputLoudness | None:
        with self.transaction():
            row = self._db.execute(
                "SELECT document FROM loudness WHERE task_id=?", (identifier,)
            ).fetchone()
            return (
                _RECORDS.decode(row[0], OutputLoudness, self._load_asset)
                if row
                else None
            )

    def _attempt(self, snapshot: EncodingSnapshot) -> None:
        self._db.execute(
            "INSERT INTO attempts VALUES (?, ?, ?, ?, ?) ON CONFLICT(task_id, number) "
            "DO UPDATE SET status=excluded.status, error=excluded.error",
            (
                snapshot.identifier,
                snapshot.attempts,
                _RECORDS.encode(snapshot.request.identity, self._save_asset),
                snapshot.status,
                snapshot.error,
            ),
        )

    def update(
        self, snapshot: EncodingSnapshot, *, request_changed: bool = False
    ) -> None:
        with self.transaction():
            if snapshot.status != EncodingStatus.COMPLETE or snapshot.error:
                self._db.execute(
                    "UPDATE tasks SET settled=0 WHERE id=?", (snapshot.identifier,)
                )
            self._db.execute(
                "UPDATE tasks SET status=?, done=?, error=?, attempt=?, producer=? "
                "WHERE id=?",
                (
                    snapshot.status,
                    snapshot.done_frames,
                    snapshot.error,
                    snapshot.attempts,
                    snapshot.in_extraction,
                    snapshot.identifier,
                ),
            )
            if request_changed:
                self._db.execute(
                    "UPDATE tasks SET request=? WHERE id=?",
                    (
                        _RECORDS.encode(snapshot.request, self._save_asset),
                        snapshot.identifier,
                    ),
                )
            self._attempt(snapshot)

    def tasks(
        self, *, recover: bool = False, include_hidden: bool = False
    ) -> tuple[EncodingSnapshot, ...]:
        result = []
        with self.transaction():
            for row in self._db.execute(
                "SELECT * FROM tasks WHERE hidden=0 OR ? ORDER BY rowid",
                (include_hidden,),
            ).fetchall():
                status = EncodingStatus(row["status"])
                error = row["error"]
                if recover and (
                    status not in TERMINAL
                    or (status == EncodingStatus.COMPLETE and not row["settled"])
                ):
                    status = EncodingStatus.INTERRUPTED
                    error = "Interrupted before encoding completed; resume when ready"
                snapshot = EncodingSnapshot(
                    identifier=row["id"],
                    validation=self.validation(row["id"]),
                    loudness=self.loudness(row["id"]),
                    request=_RECORDS.decode(
                        row["request"], EncodingRequest, self._load_asset
                    ),
                    status=status,
                    done_frames=row["done"],
                    error=error,
                    attempts=row["attempt"],
                    in_extraction=False if recover else bool(row["producer"]),
                )
                if recover:
                    self.update(snapshot)
                result.append(snapshot)
        return tuple(result)

    def settle(self, identifier: str) -> None:
        with self.transaction():
            self._db.execute("UPDATE tasks SET settled=1 WHERE id=?", (identifier,))

    def show(self, identifier: str) -> None:
        with self.transaction():
            self._db.execute("UPDATE tasks SET hidden=0 WHERE id=?", (identifier,))

    def remove(self, identifier: str) -> None:
        with self.transaction():
            self._db.execute("UPDATE tasks SET hidden=1 WHERE id=?", (identifier,))

    def add_batch(self, batch: BatchRecord) -> None:
        cues = [
            dict(
                destination=str(cue.destination),
                content=base64.b64encode(cue.content).decode("ascii"),
                required_outputs=[str(path) for path in cue.required_outputs],
            )
            for cue in batch.cues
        ]
        with self.transaction():
            self._db.execute(
                "INSERT INTO batches VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    batch.identifier,
                    str(batch.directory),
                    batch.producer_finished,
                    json.dumps(batch.expected_files),
                    json.dumps(cues),
                    batch.requires_replacement,
                    _RECORDS.encode(batch.workspace, self._save_asset)
                    if batch.workspace
                    else None,
                ),
            )

            if batch.playlists:
                self._db.execute(
                    "INSERT INTO playlists VALUES (?, ?)",
                    (
                        batch.identifier,
                        json.dumps(
                            [
                                dict(
                                    destination=str(playlist.destination),
                                    extended=playlist.extended,
                                    encoding=playlist.encoding,
                                    members=[
                                        dict(
                                            destination=str(member.destination),
                                            source_filename=member.source_filename,
                                            title=member.title,
                                        )
                                        for member in playlist.members
                                    ],
                                )
                                for playlist in batch.playlists
                            ],
                            ensure_ascii=False,
                        ),
                    ),
                )

    def _playlists(self, identifier: str) -> tuple[PlaylistDependency, ...]:
        row = self._db.execute(
            "SELECT document FROM playlists WHERE batch_id=?", (identifier,)
        ).fetchone()
        if row is None:
            return ()
        return tuple(
            PlaylistDependency(
                destination=Path(item["destination"]),
                members=tuple(
                    PlaylistMember(
                        destination=Path(member["destination"]),
                        source_filename=member["source_filename"],
                        title=member["title"],
                    )
                    for member in item["members"]
                ),
                extended=item["extended"],
                encoding=item["encoding"],
            )
            for item in json.loads(row[0])
        )

    def batches(self) -> tuple[BatchRecord, ...]:
        with self._lock:
            return tuple(
                BatchRecord(
                    identifier=row["id"],
                    playlists=self._playlists(row["id"]),
                    directory=Path(row["directory"]),
                    expected_files=tuple(json.loads(row["expected_files"])),
                    producer_finished=bool(row["producer_finished"]),
                    requires_replacement=bool(row["requires_replacement"]),
                    workspace=_RECORDS.decode(
                        row["workspace"], OutputLocation, self._load_asset
                    )
                    if row["workspace"]
                    else None,
                    cues=tuple(
                        CueDependency(
                            Path(cue["destination"]),
                            base64.b64decode(cue["content"], validate=True),
                            tuple(Path(p) for p in cue["required_outputs"]),
                        )
                        for cue in json.loads(row["cues"])
                    ),
                )
                for row in self._db.execute("SELECT * FROM batches")
            )

    def finish_batch(self, identifier: str) -> None:
        with self.transaction():
            self._db.execute(
                "UPDATE batches SET producer_finished=1 WHERE id=?", (identifier,)
            )

    def source(self, path: Path) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute(
                "SELECT * FROM sources WHERE path=?", (str(path),)
            ).fetchone()

    def sources(self) -> tuple[sqlite3.Row, ...]:
        with self._lock:
            return tuple(self._db.execute("SELECT * FROM sources"))

    def save_source(
        self, path: Path, batch_id: str | None, identity: str, *, sealed: bool
    ) -> None:
        with self.transaction():
            self._db.execute(
                "INSERT INTO sources VALUES (?, ?, ?, ?, 0) ON CONFLICT(path) "
                "DO UPDATE SET "
                "identity=excluded.identity, sealed=excluded.sealed",
                (str(path), batch_id, identity, sealed),
            )

    def cleanup_source(self, path: Path, *, finished: bool = False) -> None:
        with self.transaction():
            if finished:
                self._db.execute("DELETE FROM sources WHERE path=?", (str(path),))
            else:
                self._db.execute(
                    "UPDATE sources SET cleanup=1 WHERE path=?", (str(path),)
                )

    def publication(self, identifier: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT document FROM publications WHERE id=?", (identifier,)
            ).fetchone()
            return json.loads(row[0]) if row else None

    def save_publication(self, identifier: str, document: dict) -> None:
        with self.transaction():
            self._db.execute(
                "INSERT INTO publications VALUES (?, ?) ON CONFLICT(id) "
                "DO UPDATE SET document=excluded.document",
                (identifier, json.dumps(document)),
            )

    def published_file_record(self, destination: Path) -> dict | None:
        with self._lock:
            for row in self._db.execute("SELECT document FROM publications"):
                document = json.loads(row[0])
                if not document.get("complete"):
                    continue
                for item in document.get("items", ()):
                    if item.get("destination") == str(destination) and "sha256" in item:
                        return item
        return None

    def pending_cleanup(self) -> tuple[tuple[str, dict], ...]:
        with self._lock:
            return tuple(
                (row[0].removeprefix("replace:"), document)
                for row in self._db.execute(
                    "SELECT id, document FROM publications WHERE id LIKE 'replace:%'"
                )
                if (document := json.loads(row[1])).get("complete")
                and not document.get("cleaned")
            )

    def batch_settled(self, identifier: str) -> bool:
        with self._lock:
            rows = self._db.execute(
                "SELECT settled FROM tasks "
                "WHERE json_extract(request, '$.fields.batch_id')=?",
                (identifier,),
            ).fetchall()
            return bool(rows) and all(row[0] for row in rows)

    def save_working(self, identifier: str, path: Path) -> None:
        stat = path.stat()
        with self.transaction():
            self._db.execute(
                "INSERT INTO working VALUES (?, ?, ?, ?) "
                "ON CONFLICT(task_id) DO UPDATE SET path=excluded.path, "
                "device=excluded.device, inode=excluded.inode",
                (identifier, str(path), str(stat.st_dev), str(stat.st_ino)),
            )

    def working(self, identifier: str) -> tuple[Path, int, int] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM working WHERE task_id=?", (identifier,)
            ).fetchone()
            return (
                (Path(row["path"]), int(row["device"]), int(row["inode"]))
                if row
                else None
            )

    def forget_working(self, identifier: str) -> None:
        with self.transaction():
            self._db.execute("DELETE FROM working WHERE task_id=?", (identifier,))

    def remove_batch(self, identifier: str) -> None:
        with self.transaction():
            self._db.execute("DELETE FROM batches WHERE id=?", (identifier,))
            self._db.execute("DELETE FROM playlists WHERE batch_id=?", (identifier,))

    def prune_deleted(self) -> None:
        """Drop private history only after no remaining dependency can use it."""
        with self.transaction():
            rows = self._db.execute("SELECT id, request, hidden FROM tasks").fetchall()
            grouped: dict[str | None, list[sqlite3.Row]] = {}
            for row in rows:
                batch_id = json.loads(row["request"])["fields"].get("batch_id")
                grouped.setdefault(batch_id, []).append(row)
            for batch_id, members in grouped.items():
                if batch_id is not None:
                    if not all(row["hidden"] for row in members):
                        continue
                    if self._db.execute(
                        "SELECT 1 FROM sources WHERE batch_id=?", (batch_id,)
                    ).fetchone():
                        continue
                for row in members:
                    if not row["hidden"]:
                        continue
                    key = row["id"]
                    self._db.execute("DELETE FROM validations WHERE task_id=?", (key,))
                    self._db.execute("DELETE FROM loudness WHERE task_id=?", (key,))
                    self._db.execute("DELETE FROM tasks WHERE id=?", (key,))
                    self._db.execute("DELETE FROM attempts WHERE task_id=?", (key,))
                    self._db.execute("DELETE FROM publications WHERE id=?", (key,))
                if batch_id is not None:
                    self._db.execute(
                        "DELETE FROM publications WHERE id LIKE ? OR id=? "
                        "OR id LIKE ? OR id LIKE ?",
                        (
                            "cue:" + batch_id + ":%",
                            "replace:" + batch_id,
                            "repair:" + batch_id + ":%",
                            "playlist:" + batch_id + ":%",
                        ),
                    )
                    self._db.execute("DELETE FROM batches WHERE id=?", (batch_id,))
                    self._db.execute(
                        "DELETE FROM playlists WHERE batch_id=?", (batch_id,)
                    )
            used = set()
            for row in self._db.execute(
                "SELECT request FROM tasks UNION ALL SELECT document FROM loudness"
            ):
                pending = [json.loads(row[0])]
                while pending:
                    value = pending.pop()
                    if isinstance(value, dict):
                        if set(value) == {"asset"}:
                            used.add(value["asset"])
                        else:
                            pending.extend(value.values())
                    elif isinstance(value, list):
                        pending.extend(value)
            for row in self._db.execute("SELECT digest FROM assets").fetchall():
                if row[0] not in used:
                    self._db.execute("DELETE FROM assets WHERE digest=?", (row[0],))
                    self._assets.pop(row[0], None)

    def close(self) -> None:
        with self._lock:
            self._db.close()
            if self._lease:
                self._lease.close()
