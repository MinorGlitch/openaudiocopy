"""Opening partial native state must not silently install missing schema."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from openaudiocopy.application.extraction_tasks.store import ExtractionStore
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.library.repository import Library
from openaudiocopy.persistence.schema import initialize_schema


def schema(path: Path) -> list[tuple[str, str, str]]:
    with closing(sqlite3.connect(path)) as db, db:
        return db.execute(
            "SELECT type,name,sql FROM sqlite_master ORDER BY type,name"
        ).fetchall()


@pytest.mark.parametrize(
    ("factory", "table"),
    [(JobStore, "playlists"), (ExtractionStore, "assets")],
)
def test_partial_working_catalog_is_set_aside_unchanged(
    tmp_path: Path, factory: type[JobStore | ExtractionStore], table: str
) -> None:
    path = tmp_path / "state.sqlite3"
    factory(path).close()
    complete = schema(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f'DROP TABLE "{table}"')
    partial = schema(path)

    reopened = factory(path)
    reopened.close()

    # The missing table is not installed into the old file. It is kept as it
    # was, and a new catalog takes its place.
    assert reopened.set_aside is not None
    assert schema(reopened.set_aside) == partial
    assert schema(path) == complete


def test_partial_library_is_rejected_without_schema_changes(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    Library(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('DROP TABLE "metadata_queries"')
    before = schema(path)

    with pytest.raises(ValueError):
        Library(path)

    assert schema(path) == before


@pytest.mark.parametrize("table", ["sqliteHistory", "sqliteX"])
def test_sqlite_named_user_tables_are_not_treated_as_empty(table: str) -> None:
    with sqlite3.connect(":memory:") as db:
        db.execute(f'CREATE TABLE "{table}" (value)')
        with pytest.raises(ValueError, match="current schema"):
            initialize_schema(db, ("CREATE TABLE current(value)",))
        assert db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall() == [(table,)]


def test_failed_initialization_rolls_back_all_schema() -> None:
    with sqlite3.connect(":memory:") as db:
        with pytest.raises(sqlite3.OperationalError, match="already exists"):
            initialize_schema(
                db,
                ("CREATE TABLE first(value)", "CREATE TABLE first(value)"),
            )
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == []

        initialize_schema(db, ("CREATE TABLE current(value)",))
        assert db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall() == [("current",)]
