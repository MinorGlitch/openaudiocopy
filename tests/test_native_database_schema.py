"""Opening partial native state must not silently install missing schema."""

import sqlite3
from pathlib import Path

import pytest

from openaudiocopy.application.extraction_tasks.store import ExtractionStore
from openaudiocopy.encoding.store import JobStore
from openaudiocopy.library.repository import Library
from openaudiocopy.persistence.schema import initialize_schema


@pytest.mark.parametrize(
    ("factory", "table"),
    [
        (JobStore, "playlists"),
        (ExtractionStore, "audio_records"),
        (Library, "metadata_queries"),
    ],
)
def test_partial_database_is_rejected_without_schema_changes(
    tmp_path: Path,
    factory: type[JobStore | ExtractionStore | Library],
    table: str,
) -> None:
    path = tmp_path / "state.sqlite3"
    store = factory(path)
    if isinstance(store, JobStore | ExtractionStore):
        store.close()

    with sqlite3.connect(path) as db:
        db.execute(f'DROP TABLE "{table}"')
        before = db.execute(
            "SELECT type,name,sql FROM sqlite_master ORDER BY type,name"
        ).fetchall()

    with pytest.raises(ValueError):
        reopened = factory(path)
        if isinstance(reopened, JobStore | ExtractionStore):
            reopened.close()

    with sqlite3.connect(path) as db:
        after = db.execute(
            "SELECT type,name,sql FROM sqlite_master ORDER BY type,name"
        ).fetchall()
    assert after == before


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
