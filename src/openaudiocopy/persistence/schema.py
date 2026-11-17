"""Create fresh private databases and reject changed schemas without migrations."""

import sqlite3
from functools import lru_cache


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
