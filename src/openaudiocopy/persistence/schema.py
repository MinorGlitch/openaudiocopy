"""Create private databases; set aside those of another layout. No migrations."""

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)


def _definitions(db: sqlite3.Connection) -> tuple[tuple[str, ...], ...]:
    return tuple(
        tuple(row)
        for row in db.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master "
            "WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name"
        )
    )


@lru_cache(maxsize=8)
def _expected(statements: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    db = sqlite3.connect(":memory:")
    try:
        for statement in statements:
            db.execute(statement)
        return _definitions(db)
    finally:
        db.close()


def validate_schema(db: sqlite3.Connection, statements: tuple[str, ...]) -> None:
    if _definitions(db) != _expected(statements):
        raise ValueError("Saved database does not match the current schema")


def initialize_schema(db: sqlite3.Connection, statements: tuple[str, ...]) -> None:
    if _definitions(db):
        validate_schema(db, statements)
        return

    with db:
        db.execute("BEGIN IMMEDIATE")
        for statement in statements:
            db.execute(statement)


@dataclass(frozen=True, slots=True)
class RecordFormat:
    """The format of the encoded records a database keeps in some tables."""

    fingerprint: str
    tables: tuple[str, ...]

    @property
    def stamp(self) -> int:
        """Return the fingerprint as SQLite's 32-bit user version, never zero."""
        return int(self.fingerprint[:7], 16) + 1


def open_database(
    path: Path,
    statements: tuple[str, ...],
    records: RecordFormat | None = None,
) -> tuple[sqlite3.Connection, Path | None]:
    """Open a private database, setting aside a file this version cannot use.

    A file with another table layout, one that is no database, or one that
    holds `records` of another format is renamed and a fresh database takes
    its place, so saved state from another version never stops the
    application. Returns the connection and the renamed file.
    """
    try:
        return _connect(path, statements, records), None
    except sqlite3.OperationalError:
        # A locked or unwritable file is not evidence of another format.
        raise
    except ValueError, sqlite3.DatabaseError:
        set_aside = _set_aside(path)

    logger.warning(
        "%s was written in another format and was set aside as %s",
        path.name,
        set_aside.name,
    )
    return _connect(path, statements, records), set_aside


def _connect(
    path: Path, statements: tuple[str, ...], records: RecordFormat | None
) -> sqlite3.Connection:
    db = sqlite3.connect(path, check_same_thread=False)
    try:
        initialize_schema(db, statements)
        if records is not None:
            _claim_record_format(db, records)
    except BaseException:
        db.close()
        raise
    return db


def _claim_record_format(db: sqlite3.Connection, records: RecordFormat) -> None:
    """Mark the database with the format, unless it holds records of another."""
    (stamp,) = db.execute("PRAGMA user_version").fetchone()
    if stamp == records.stamp:
        return

    for table in records.tables:
        if db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() is not None:
            raise ValueError("Saved database holds records of another format")
    # Nothing in it depends on the format, so it can be used from here on.
    db.execute(f"PRAGMA user_version = {records.stamp}")


def _set_aside(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.stem}.set-aside-{stamp}{path.suffix}")
    number = 1
    while target.exists():
        number += 1
        target = path.with_name(f"{path.stem}.set-aside-{stamp}-{number}{path.suffix}")

    path.rename(target)
    # SQLite keeps uncommitted pages beside the database in these two files.
    for sidecar in ("-wal", "-shm"):
        companion = path.with_name(path.name + sidecar)
        if companion.exists():
            companion.rename(target.with_name(target.name + sidecar))
    return target
