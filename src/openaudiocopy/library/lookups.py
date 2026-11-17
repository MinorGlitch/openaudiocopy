"""Durable metadata queries and reviewed commits in the native library."""

import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from uuid import uuid4

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.metadata.models import LookupResult
from openaudiocopy.metadata.providers import provider_info
from openaudiocopy.persistence.records import RecordCodec

from .model import DiscRecord
from .query import LibraryRow
from .repository import Library, StalePreviewError

MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_CODEC = RecordCodec(LookupResult)
_SUMMARY_COLUMNS = (
    "q.id,q.disc_id,q.provider,q.expected_hash,q.state,q.message,d.title,d.artist"
)


class LookupState(StrEnum):
    PENDING = "pending"
    READY = "ready"
    ABSENT = "absent"
    ERROR = "error"
    APPLIED = "applied"


@dataclass(frozen=True, slots=True)
class SavedLookup:
    identifier: str
    disc_id: str
    provider: str
    expected_hash: str
    state: LookupState
    title: str
    artist: str
    message: str


class LookupStore:
    def __init__(self, library: Library) -> None:
        self.library = library

    def enqueue(
        self,
        selected: tuple[LibraryRow, ...],
        provider: str,
        cancel: CancellationToken,
    ) -> None:
        if not provider_info(provider).online:
            raise ValueError("Choose an online metadata provider")
        with self.library._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                for selected_row in selected:
                    cancel.check()
                    row = db.execute(
                        "SELECT content_hash FROM discs WHERE id=?",
                        (selected_row.identifier,),
                    ).fetchone()
                    if row is None or row["content_hash"] != selected_row.content_hash:
                        raise StalePreviewError(
                            "A selected disc changed; refresh the library first"
                        )
                    db.execute(
                        """INSERT INTO metadata_queries
                        (id,disc_id,provider,expected_hash,state)
                        VALUES(?,?,?,?,'pending')
                        ON CONFLICT(disc_id,provider) DO UPDATE SET
                        id=excluded.id,expected_hash=excluded.expected_hash,state='pending',
                        message='',response=NULL,updated_at=CURRENT_TIMESTAMP""",
                        (
                            str(uuid4()),
                            selected_row.identifier,
                            provider,
                            selected_row.content_hash,
                        ),
                    )
                cancel.check()
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def list(
        self, *, offset: int = 0, limit: int = 200
    ) -> tuple[tuple[SavedLookup, ...], int]:
        if offset < 0 or not 1 <= limit <= 1000:
            raise ValueError("Invalid query page")
        with self.library._connection() as db:
            db.execute("BEGIN")
            count = db.execute("SELECT count(*) FROM metadata_queries").fetchone()[0]
            rows = db.execute(
                f"""SELECT {_SUMMARY_COLUMNS} FROM metadata_queries q JOIN discs d
                ON d.id=q.disc_id ORDER BY q.created_at,q.id LIMIT ? OFFSET ?""",
                (limit, offset),
            ).fetchall()
        return tuple(self._row(row) for row in rows), count

    @staticmethod
    def _row(row: sqlite3.Row) -> SavedLookup:
        return SavedLookup(
            identifier=row["id"],
            disc_id=row["disc_id"],
            provider=row["provider"],
            expected_hash=row["expected_hash"],
            state=LookupState(row["state"]),
            title=row["title"] or "",
            artist=row["artist"] or "",
            message=row["message"],
        )

    def next_pending(self) -> SavedLookup | None:
        with self.library._connection() as db:
            row = db.execute(f"""SELECT {_SUMMARY_COLUMNS} FROM metadata_queries q
                JOIN discs d ON d.id=q.disc_id WHERE q.state='pending'
                ORDER BY q.created_at,q.id LIMIT 1""").fetchone()
        return self._row(row) if row else None

    def finish(
        self, job: SavedLookup, result: LookupResult | None, error: str = ""
    ) -> None:
        text = None
        state = LookupState.ERROR
        if result is not None:
            text = _CODEC.encode(result)
            if len(text.encode("utf-8")) > MAX_RESPONSE_BYTES:
                raise ValueError("Metadata results exceed the saved-query limit")
            state = LookupState.READY if result.candidates else LookupState.ABSENT
        with self.library._connection() as db:
            db.execute(
                """UPDATE metadata_queries SET state=?,message=?,response=?,
                updated_at=CURRENT_TIMESTAMP WHERE id=? AND state='pending'""",
                (state, error, text, job.identifier),
            )

    def review(self, job: SavedLookup) -> tuple[DiscRecord, LookupResult]:
        with self.library._connection() as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT * FROM metadata_queries WHERE id=?", (job.identifier,)
            ).fetchone()
            if row is None or row["state"] != LookupState.READY:
                raise ValueError("This lookup is no longer ready for review")
            current = Library._get(db, job.disc_id)
            if current.content_hash != row["expected_hash"]:
                raise StalePreviewError(
                    "This disc changed after lookup. "
                    "Select it in the library and look it up again."
                )
            text = row["response"]
            if (
                not isinstance(text, str)
                or len(text.encode("utf-8")) > MAX_RESPONSE_BYTES
            ):
                raise ValueError("Invalid saved metadata results")
            return current, _CODEC.decode(text, LookupResult)

    def apply(
        self, job: SavedLookup, record: DiscRecord, cancel: CancellationToken
    ) -> DiscRecord:
        with self.library._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cancel.check()
                row = db.execute(
                    "SELECT q.state,q.expected_hash,d.revision "
                    "FROM metadata_queries q JOIN discs d ON d.id=q.disc_id "
                    "WHERE q.id=? AND q.disc_id=?",
                    (job.identifier, job.disc_id),
                ).fetchone()
                if row is None or row["state"] != LookupState.READY:
                    raise StalePreviewError(
                        "This lookup changed; reopen it before applying"
                    )
                current = Library._get(db, job.disc_id)
                if (
                    current.content_hash != row["expected_hash"]
                    or record.identifier != current.identifier
                ):
                    raise StalePreviewError(
                        "This disc changed; look it up again before applying"
                    )
                if (
                    record.lead_out != current.lead_out
                    or tuple((t.number, t.start, t.duration) for t in record.tracks)
                    != tuple((t.number, t.start, t.duration) for t in current.tracks)
                    or record.checksums != current.checksums
                ):
                    raise ValueError(
                        "Metadata review cannot change disc positions "
                        "or checksum history"
                    )
                Library._write(db, record, row["revision"] + 1)
                db.execute(
                    "UPDATE metadata_queries SET state='applied',response=NULL "
                    "WHERE id=?",
                    (job.identifier,),
                )
                cancel.check()
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return record

    def remove(self, identifiers: tuple[str, ...], cancel: CancellationToken) -> None:
        with self.library._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                for identifier in identifiers:
                    cancel.check()
                    db.execute("DELETE FROM metadata_queries WHERE id=?", (identifier,))
                cancel.check()
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def retry(self, jobs: tuple[SavedLookup, ...], cancel: CancellationToken) -> None:
        with self.library._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                for job in jobs:
                    cancel.check()
                    current = Library._get(db, job.disc_id)
                    if current.content_hash != job.expected_hash:
                        raise StalePreviewError(
                            "This disc changed. "
                            "Select it in the library and look it up again."
                        )
                    db.execute(
                        """UPDATE metadata_queries SET id=?,state='pending',
                        response=NULL,message='' WHERE id=?""",
                        (str(uuid4()), job.identifier),
                    )
                cancel.check()
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
