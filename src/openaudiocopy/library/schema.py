"""Native SQLite schema. EAC fields and parser staging never live here."""

import sqlite3

from openaudiocopy.persistence.schema import validate_schema

APPLICATION_ID = 0x4F414343
VERSION = 1


def validate_library_schema(db: sqlite3.Connection) -> None:
    """Apply the same format requirements to opened libraries and restored backups."""
    validate_schema(db, SCHEMA)
    version = db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    if version != VERSION:
        raise ValueError("Unsupported library schema version")


LOOKUP_SCHEMA = """CREATE TABLE metadata_queries(
    id TEXT PRIMARY KEY,
    disc_id TEXT NOT NULL REFERENCES discs(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    expected_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','ready','absent','error','applied')),
    message TEXT NOT NULL DEFAULT '',
    response TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(disc_id,provider)
)"""

SCHEMA = (
    "CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, "
    "applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)",
    """CREATE TABLE discs(
        id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
        toc_hash TEXT, content_hash TEXT NOT NULL, lead_out INTEGER,
        title TEXT, artist TEXT, composer TEXT, performer TEXT, conductor TEXT,
        ensemble TEXT, publisher TEXT, year TEXT, genre TEXT, comment TEXT,
        category TEXT, upc TEXT, extended TEXT, disc_number INTEGER,
        disc_count INTEGER, track_number_start INTEGER, various_artists INTEGER,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    "CREATE INDEX discs_toc ON discs(toc_hash)",
    "CREATE INDEX discs_content ON discs(content_hash)",
    "CREATE INDEX discs_browse ON discs(artist,title,id)",
    """CREATE TABLE tracks(
        disc_id TEXT NOT NULL REFERENCES discs(id) ON DELETE CASCADE,
        number INTEGER NOT NULL CHECK(number BETWEEN 1 AND 99),
        title TEXT, artist TEXT, composer TEXT, extended TEXT,
        start INTEGER, duration INTEGER CHECK(duration > 0),
        PRIMARY KEY(disc_id, number)
    )""",
    """CREATE TABLE disc_identifiers(
        disc_id TEXT NOT NULL REFERENCES discs(id) ON DELETE CASCADE,
        scheme TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(disc_id, scheme, value)
    )""",
    "CREATE INDEX external_identifiers ON disc_identifiers(scheme, value)",
    """CREATE TABLE checksum_results(
        disc_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL, track_number INTEGER NOT NULL,
        algorithm TEXT NOT NULL, zero_samples TEXT NOT NULL, pcm_format TEXT NOT NULL,
        purpose TEXT NOT NULL, value TEXT NOT NULL, origin TEXT NOT NULL,
        run_id TEXT, presence TEXT NOT NULL,
        disc_toc TEXT, start_frame INTEGER, frame_count INTEGER,
        read_offset_frames INTEGER, processing TEXT,
        complete INTEGER CHECK(complete IN (0,1)),
        PRIMARY KEY(disc_id, fingerprint),
        FOREIGN KEY(disc_id, track_number)
            REFERENCES tracks(disc_id, number) ON DELETE CASCADE
    )""",
    "CREATE INDEX checksum_runs ON checksum_results(run_id)",
    "CREATE TABLE artwork("
    "digest TEXT PRIMARY KEY, media_type TEXT NOT NULL, data BLOB NOT NULL)",
    """CREATE TABLE disc_artwork(
        disc_id TEXT NOT NULL REFERENCES discs(id) ON DELETE CASCADE,
        digest TEXT NOT NULL REFERENCES artwork(digest), role TEXT NOT NULL,
        position INTEGER NOT NULL, PRIMARY KEY(disc_id, position)
    )""",
    """CREATE TABLE metadata_tags(
        disc_id TEXT NOT NULL REFERENCES discs(id) ON DELETE CASCADE,
        track_number INTEGER NOT NULL CHECK(track_number BETWEEN 0 AND 99),
        position INTEGER NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY(disc_id, track_number, position)
    )""",
    LOOKUP_SCHEMA,
    "INSERT INTO schema_migrations(version) VALUES(1)",
)
