"""Native library backups and portable text exports, streamed in worker jobs."""

import csv
import json
import os
import sqlite3
import tempfile
from collections.abc import Iterable, Mapping
from contextlib import closing
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.library.export_lines import (
    export_lines,
    recorded_copy_crcs,
    validate_export_line,
)
from openaudiocopy.library.model import DiscRecord
from openaudiocopy.library.repository import Library
from openaudiocopy.library.schema import APPLICATION_ID, validate_library_schema


def _separate(library: Library, path: Path) -> None:
    if path.resolve() == library.path.resolve() or (
        path.exists() and path.samefile(library.path)
    ):
        raise ValueError("Choose a file other than the current library")


def backup_library(
    library: Library, destination: Path, cancel: CancellationToken
) -> None:
    _separate(library, destination)
    descriptor, name = tempfile.mkstemp(dir=destination.parent, prefix=".oac-library-")
    os.close(descriptor)
    temporary = Path(name)
    try:
        with (
            library._connection() as source,
            closing(sqlite3.connect(temporary)) as out,
        ):
            source.backup(out, pages=128, progress=lambda *_args: cancel.check())
        cancel.check()
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def restore_library(library: Library, source: Path, cancel: CancellationToken) -> int:
    """Replace saved discs atomically, retaining the application's native schema."""
    _separate(library, source)
    cancel.check()
    try:
        return _restore_records(library, source, cancel)
    except sqlite3.OperationalError:
        cancel.check()
        raise


def _restore_records(library: Library, source: Path, cancel: CancellationToken) -> int:
    uri = source.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as incoming:
        incoming.row_factory = sqlite3.Row
        incoming.set_progress_handler(lambda: int(cancel.cancelled), 1000)
        incoming.execute("BEGIN")
        if incoming.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("This is not an OpenAudioCopy library backup")
        validate_library_schema(incoming)
        if incoming.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("The library backup is damaged")
        if incoming.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("The library backup contains broken references")

        with library._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                # Restored rows replace the reviewed records. Do not reuse their
                # revisions, even when the backup contains the same metadata.
                revision = db.execute(
                    "SELECT COALESCE(MAX(revision),0)+1 FROM discs"
                ).fetchone()[0]
                db.execute("DELETE FROM discs")
                db.execute("DELETE FROM artwork")
                count = 0
                for row in incoming.execute(
                    "SELECT id,content_hash,toc_hash FROM discs"
                ):
                    cancel.check()
                    record = Library._get(incoming, row["id"])
                    if (
                        record.content_hash != row["content_hash"]
                        or record.toc_hash != row["toc_hash"]
                    ):
                        raise ValueError("A backup record failed validation")
                    Library._write(db, record, revision=revision)
                    count += 1
                cancel.check()
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
    return count


def export_records(
    library: Library,
    identifiers: tuple[str, ...],
    destination: Path,
    cancel: CancellationToken,
    *,
    csv_format: bool,
) -> None:
    _separate(library, destination)
    with library._connection() as db:
        db.execute("BEGIN")
        records = (Library._get(db, identifier) for identifier in identifiers)
        export_metadata(records, destination, cancel, csv_format=csv_format)


def export_metadata(
    records: Iterable[DiscRecord],
    destination: Path,
    cancel: CancellationToken,
    *,
    csv_format: bool,
) -> None:
    descriptor, name = tempfile.mkstemp(dir=destination.parent, prefix=".oac-export-")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            if csv_format:
                writer.writerow(
                    [
                        "Disc ID",
                        "Album artist",
                        "Album",
                        "Year",
                        "Genre",
                        "Comment",
                        "UPC",
                        "Disc number",
                        "Disc total",
                        "Track",
                        "Title",
                        "Artist",
                        "Composer",
                        "Album tags",
                        "Track tags",
                    ]
                )
            for record in records:
                cancel.check()
                album = record.metadata
                if csv_format:
                    for track in record.tracks or (None,):
                        writer.writerow(
                            [
                                record.identifier,
                                album.artist,
                                album.title,
                                album.year,
                                album.genre,
                                album.comment,
                                album.upc,
                                album.disc_number,
                                album.disc_count,
                                track.number if track else "",
                                track.title if track else "",
                                track.artist if track else "",
                                track.composer if track else "",
                                json.dumps(
                                    record.tags,
                                    ensure_ascii=False,
                                ),
                                json.dumps(
                                    track.tags if track else (),
                                    ensure_ascii=False,
                                ),
                            ]
                        )
                else:
                    stream.write(record_text(record) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        cancel.check()
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def export_db_text(
    records: Iterable[tuple[DiscRecord, Mapping[int, str] | None, str | None]],
    destination: Path,
    template: str,
    cancel: CancellationToken,
) -> None:
    """Write EAC's DB Text File: export lines in UTF-16 with a BOM and CRLF.

    Each record comes with its copy CRCs and freedb ID, or None to use the
    record's saved values.
    """
    validate_export_line(template)
    descriptor, name = tempfile.mkstemp(dir=destination.parent, prefix=".oac-export-")
    temporary = Path(name)

    try:
        with os.fdopen(descriptor, "w", encoding="utf-16-le", newline="") as stream:
            stream.write("\ufeff")

            for record, copy_crcs, cddb_identifier in records:
                cancel.check()
                lines = export_lines(
                    record,
                    template,
                    copy_crcs=copy_crcs,
                    cddb_identifier=cddb_identifier,
                )
                for line in lines:
                    stream.write(line + "\r\n")

            stream.flush()
            os.fsync(stream.fileno())

        cancel.check()
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def export_library_db_text(
    library: Library,
    destination: Path,
    template: str,
    cancel: CancellationToken,
) -> int:
    """Export every saved disc, ordered by artist and title as EAC reads its
    database. Returns the number of discs written."""
    _separate(library, destination)
    validate_export_line(template)

    with library._connection() as db:
        db.execute("BEGIN")
        identifiers = [
            row["id"]
            for row in db.execute("SELECT id FROM discs ORDER BY artist,title,id")
        ]
        records = (
            (Library._get(db, identifier), None, None) for identifier in identifiers
        )
        export_db_text(records, destination, template, cancel)

    return len(identifiers)


def saved_copy_crcs(library_path: Path, record: DiscRecord) -> dict[int, str]:
    """The library's copy CRCs for the disc a presentation record describes.

    Uses the record's library identity, otherwise one unambiguous TOC match. A
    missing library is not created.
    """
    if not library_path.exists():
        return {}

    library = Library(library_path)
    saved = None

    try:
        saved = library.get(record.identifier)
    except LookupError, ValueError:
        if record.toc_hash is not None:
            matches = library.find_by_toc(record.toc_hash)
            if len(matches) == 1:
                saved = matches[0]

    if saved is None or saved.toc_hash != record.toc_hash:
        return {}

    return recorded_copy_crcs(saved)


def record_text(record: DiscRecord) -> str:
    """Human-readable disc information, with repeated tags on separate lines."""
    album = record.metadata
    lines = [
        f"{album.artist or ''} — {album.title or ''}",
        f"Disc ID: {record.identifier}",
    ]
    for name, value in (
        ("Year", album.year),
        ("Genre", album.genre),
        ("Comment", album.comment),
        ("UPC", album.upc),
        ("Disc number", album.disc_number),
        ("Disc total", album.disc_count),
    ):
        if value is not None:
            lines.append(f"{name}: {value}")
    for key, value in record.tags:
        lines.append(f"{key}: {value}")
    for identifier in record.identifiers:
        lines.append(f"{identifier.scheme}: {identifier.value}")
    for track in record.tracks:
        lines.append(f"{track.number:02d}. {track.title or ''}")
        if track.artist:
            lines.append(f"    Artist: {track.artist}")
        if track.composer:
            lines.append(f"    Composer: {track.composer}")
        for key, value in track.tags:
            lines.append(f"    {key}: {value}")
    return "\n".join(lines) + "\n"
