"""Library maintenance keeps metadata/history intact and bounds display work."""

import csv
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from support.library import disc

from openaudiocopy.application.library_files import (
    backup_library,
    export_records,
    restore_library,
)
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.checksums import (
    ChecksumAlgorithm,
    ChecksumDefinition,
    ChecksumPurpose,
    ChecksumResult,
    PcmCoverage,
)
from openaudiocopy.library.merge import MergeMode
from openaudiocopy.library.model import DiscIdentifier, DiscRecord
from openaudiocopy.library.query import (
    LibraryFilter,
    LibraryQuery,
    delete_records,
    search_library,
)
from openaudiocopy.library.repository import Library, StalePreviewError


def save(library: Library, *records: DiscRecord) -> None:
    for record in records:
        library.commit(library.preview((record,)), {0: MergeMode.SEPARATE})


def test_unicode_literal_search_tracks_identifiers_filters_and_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path / "library.sqlite")
    first = disc("Песен 100%_good")
    first = replace(first, tracks=(replace(first.tracks[0], title="МОРЕ"),))
    second = replace(
        disc("Other edition"),
        identifiers=(DiscIdentifier("release", "catalog-123"),),
        artwork=(),
    )
    third = replace(
        disc("Unknown", start=75),
        metadata=replace(first.metadata, title=None),
        artwork=(),
    )
    save(library, first, second, third)
    token = CancellationToken()
    assert search_library(library, LibraryQuery("песен"), token).count == 1
    assert search_library(library, LibraryQuery("море"), token).count == 1
    assert search_library(library, LibraryQuery("%_"), token).count == 1
    assert search_library(library, LibraryQuery("CATALOG-123"), token).count == 1
    assert (
        search_library(
            library, LibraryQuery(filter=LibraryFilter.MISSING_METADATA), token
        ).count
        == 1
    )
    assert (
        search_library(
            library, LibraryQuery(filter=LibraryFilter.MISSING_ARTWORK), token
        ).count
        == 2
    )
    duplicates = search_library(
        library, LibraryQuery(filter=LibraryFilter.DUPLICATES), token
    )
    assert duplicates.count == 2
    assert len({row.identifier for row in duplicates.rows}) == 2
    monkeypatch.setattr(
        Library,
        "_get",
        lambda *_args: pytest.fail("Search must not load artwork or full records"),
    )
    pages = [
        search_library(library, LibraryQuery(), token, limit=1, offset=i)
        for i in range(3)
    ]
    assert len({page.rows[0].identifier for page in pages}) == 3
    assert all(page.count == 3 for page in pages)


def test_delete_selection_is_atomic_when_one_record_changed(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    save(library, disc(), disc("Other", start=75))
    selected = search_library(library, LibraryQuery(), CancellationToken()).rows
    changed = library.get(selected[1].identifier)
    library.update(
        replace(changed, metadata=replace(changed.metadata, title="New edit")),
        changed.content_hash,
    )
    with pytest.raises(StalePreviewError):
        delete_records(library, selected, CancellationToken())
    assert library.count() == 2
    assert library.get(selected[0].identifier)
    current = search_library(library, LibraryQuery(), CancellationToken()).rows
    assert delete_records(library, current, CancellationToken()) == 2
    with library._connection() as db:
        assert db.execute("SELECT count(*) FROM artwork").fetchone()[0] == 0


def test_backup_restore_and_exports_preserve_native_values(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    source = replace(
        disc('Album, "quoted"'), tags=(("GENRE", "First"), ("GENRE", "Second"))
    )
    save(library, source)
    identifier = library.list_discs()[0][0]
    before = library.get(identifier)
    token = CancellationToken()
    backup = tmp_path / "backup.sqlite3"
    backup_library(library, backup, token)
    snapshot = backup.read_bytes()
    library.update(
        replace(
            before,
            artwork=(),
            tags=(),
            metadata=replace(before.metadata, title="Changed"),
        ),
        before.content_hash,
    )
    assert restore_library(library, backup, token) == 1
    assert library.get(identifier) == before
    assert backup.read_bytes() == snapshot
    csv_path = tmp_path / "list.csv"
    text_path = tmp_path / "list.txt"
    export_records(library, (identifier,), csv_path, token, csv_format=True)
    export_records(library, (identifier,), text_path, token, csv_format=False)
    with csv_path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["Album"] == before.metadata.title
    assert json.loads(rows[0]["Album tags"]) == [
        ["GENRE", "First"],
        ["GENRE", "Second"],
    ]
    assert "GENRE: First\nGENRE: Second" in text_path.read_text()


@pytest.mark.parametrize("through_empty", [False, True])
@pytest.mark.parametrize("mode", [MergeMode.FILL_MISSING, MergeMode.USE_IMPORTED])
def test_restore_rejects_old_import_review_and_preserves_restored_metadata(
    tmp_path: Path, through_empty: bool, mode: MergeMode
) -> None:
    library = Library(tmp_path / "library.sqlite")
    save(library, disc("Before restore"))
    before = library.get(library.list_discs()[0][0])
    incoming = replace(
        before, metadata=replace(before.metadata, title="Imported title", genre="Jazz")
    )
    unrelated = replace(disc("New disc", start=200), identifiers=())
    preview = library.preview((unrelated, incoming))
    backup = tmp_path / "backup.sqlite3"
    token = CancellationToken()
    backup_library(library, backup, token)
    restored = replace(
        before,
        metadata=replace(
            before.metadata, title="Restored title", comment="Restored comment"
        ),
    )
    Library(backup).update(restored, before.content_hash)

    if through_empty:
        empty = Library(tmp_path / "empty.sqlite3")
        assert restore_library(library, empty.path, token) == 0
    assert restore_library(library, backup, token) == 1

    # Reopening the repository must not bypass a check kept only in UI memory.
    reopened = Library(library.path)
    with pytest.raises(StalePreviewError, match="review the import again"):
        reopened.commit(preview, {1: mode})
    assert reopened.count() == 1
    assert reopened.get(before.identifier) == restored

    # A fresh review merges into the restored values and can still fill omissions.
    fresh = reopened.preview((incoming,))
    assert reopened.commit(fresh).updated == 1
    current = reopened.get(before.identifier)
    assert current.metadata.title == "Restored title"
    assert current.metadata.comment == "Restored comment"
    assert current.metadata.genre == "Jazz"


def test_restore_advances_revisions_even_when_restoring_unchanged_records(
    tmp_path: Path,
) -> None:
    library = Library(tmp_path / "library.sqlite")
    save(library, disc())
    before = library.get(library.list_discs()[0][0])
    incoming = replace(before, metadata=replace(before.metadata, genre="Jazz"))
    preview = library.preview((incoming,))
    backup = tmp_path / "backup.sqlite3"
    token = CancellationToken()
    backup_library(library, backup, token)

    for _ in range(2):
        assert restore_library(library, backup, token) == 1
        with pytest.raises(StalePreviewError, match="review the import again"):
            library.commit(preview)
        fresh = library.preview((incoming,))
        assert fresh[0].revision is not None and preview[0].revision is not None
        assert fresh[0].revision > preview[0].revision
        preview = fresh

    assert library.commit(preview).updated == 1


def test_invalid_or_cancelled_restore_preserves_current_library(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    save(library, disc("Current"))
    before = library.get(library.list_discs()[0][0])
    backup = tmp_path / "backup.sqlite3"
    backup_library(library, backup, CancellationToken())
    with closing(sqlite3.connect(backup)) as db, db:
        db.execute("UPDATE discs SET title='Changed without hash'")
    with pytest.raises(ValueError, match="validation"):
        restore_library(library, backup, CancellationToken())
    assert library.get(before.identifier) == before
    cancelled = CancellationToken()
    cancelled.cancel()
    with pytest.raises(JobCancelled):
        restore_library(library, backup, cancelled)
    assert library.get(before.identifier) == before
    destination = tmp_path / "existing.txt"
    destination.write_bytes(b"keep")
    with pytest.raises(JobCancelled):
        export_records(
            library, (before.identifier,), destination, cancelled, csv_format=False
        )
    assert destination.read_bytes() == b"keep"
    with pytest.raises(JobCancelled):
        backup_library(library, destination, cancelled)
    assert destination.read_bytes() == b"keep"


def test_library_cannot_overwrite_itself_through_a_hard_link(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    save(library, disc())
    alias = tmp_path / "alias.sqlite3"
    alias.hardlink_to(library.path)
    with pytest.raises(ValueError, match="other than"):
        backup_library(library, alias, CancellationToken())
    with pytest.raises(ValueError, match="other than"):
        restore_library(library, alias, CancellationToken())


def test_backup_preserves_checksum_history_and_partial_restore_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path / "library.sqlite")
    record = disc()
    assert record.toc_hash is not None
    checksum = ChecksumResult(
        track_number=1,
        definition=ChecksumDefinition(ChecksumAlgorithm.CRC32),
        purpose=ChecksumPurpose.COPY,
        value="1234ABCD",
        origin="openaudiocopy",
        run_id="known-run",
        coverage=PcmCoverage(
            disc_toc=record.toc_hash,
            start_frame=0,
            frame_count=8820000,
            read_offset_frames=-47,
            complete=False,
        ),
    )
    save(library, replace(record, checksums=(checksum,)), disc("Other"))
    backup = tmp_path / "backup.sqlite3"
    backup_library(library, backup, CancellationToken())
    originals = tuple(library.get(row[0]) for row in library.list_discs())
    preview = library.preview(originals)
    token = CancellationToken()
    write = Library._write

    def interrupt(db: sqlite3.Connection, record: DiscRecord, revision: int) -> None:
        write(db, record, revision)
        token.cancel()

    with monkeypatch.context() as patch:
        patch.setattr(Library, "_write", staticmethod(interrupt))
        with pytest.raises(JobCancelled):
            restore_library(library, backup, token)
    assert tuple(library.get(row[0]) for row in library.list_discs()) == originals
    assert library.commit(preview).unchanged == len(originals)
    assert restore_library(library, backup, CancellationToken()) == 2
    restored = tuple(library.get(row[0]) for row in library.list_discs())
    assert restored == originals
    assert any(item.checksums == (checksum,) for item in restored)


def test_large_library_returns_bounded_pages_without_loading_artwork(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = Library(tmp_path / "library.sqlite")
    with library._connection() as db:
        db.execute("BEGIN")
        for index in range(2201):
            record = disc(f"Album {index:04d}")
            Library._write(db, record, revision=1)
        db.execute("COMMIT")
    monkeypatch.setattr(
        Library, "_get", lambda *_args: pytest.fail("Do not load full records")
    )
    page = search_library(
        library, LibraryQuery(sort="title"), CancellationToken(), offset=2000
    )
    assert page.count == 2201
    assert len(page.rows) == 200
    assert page.rows[0].title == "Album 2000"
    last = search_library(
        library, LibraryQuery(sort="title"), CancellationToken(), offset=2400
    )
    assert last.offset == 2200 and len(last.rows) == 1


def test_restore_rejects_unconfirmed_early_checksum_schema(tmp_path: Path) -> None:
    library = Library(tmp_path / "library.sqlite")
    save(library, disc())
    original = library.get(library.list_discs()[0][0])
    backup = tmp_path / "backup.sqlite3"
    backup_library(library, backup, CancellationToken())
    with closing(sqlite3.connect(backup)) as db, db:
        db.execute("PRAGMA writable_schema=ON")
        sql = db.execute(
            "SELECT sql FROM sqlite_schema WHERE name='checksum_results'"
        ).fetchone()[0]
        db.execute(
            "UPDATE sqlite_schema SET sql=? WHERE name='checksum_results'",
            (
                sql.replace(
                    "complete INTEGER CHECK",
                    "complete INTEGER NOT NULL DEFAULT 1 CHECK",
                ),
            ),
        )
        db.execute("PRAGMA writable_schema=OFF")
    with pytest.raises(ValueError, match="does not match the current schema"):
        restore_library(library, backup, CancellationToken())
    assert library.get(original.identifier) == original
