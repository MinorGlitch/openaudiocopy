"""Paged library searches without loading artwork or complete disc records."""

import sqlite3
from dataclasses import dataclass
from enum import StrEnum

from openaudiocopy.core.control import CancellationToken

from .repository import Library, StalePreviewError


class LibraryFilter(StrEnum):
    ALL = "All discs"
    MISSING_METADATA = "Missing metadata"
    MISSING_ARTWORK = "Missing artwork"
    DUPLICATES = "Same disc layout"


@dataclass(frozen=True, slots=True)
class LibraryQuery:
    text: str = ""
    filter: LibraryFilter = LibraryFilter.ALL
    sort: str = "artist"

    def __post_init__(self) -> None:
        if len(self.text) > 1000 or self.sort not in ("artist", "title", "year"):
            raise ValueError("Invalid library search")
        if not isinstance(self.filter, LibraryFilter):
            raise ValueError("Invalid library filter")


@dataclass(frozen=True, slots=True)
class LibraryRow:
    identifier: str
    content_hash: str
    artist: str
    title: str
    year: str
    tracks: int
    artwork: bool
    toc_hash: str | None


@dataclass(frozen=True, slots=True)
class LibraryPage:
    rows: tuple[LibraryRow, ...]
    count: int
    offset: int


def _where(query: LibraryQuery) -> tuple[str, tuple[str, ...]]:
    conditions = []
    parameters = ()
    if query.text.strip():
        # instr treats percent/underscore literally. Python casefold also handles
        # non-ASCII names, unlike SQLite's built-in NOCASE collation.
        conditions.append("""(
            instr(casefold(coalesce(d.artist,'') || char(10) ||
                           coalesce(d.title,'') || char(10) || coalesce(d.upc,'')),?)
            OR EXISTS(SELECT 1 FROM tracks t WHERE t.disc_id=d.id AND
                instr(casefold(coalesce(t.title,'') || char(10) ||
                               coalesce(t.artist,'')),?))
            OR EXISTS(SELECT 1 FROM disc_identifiers i WHERE i.disc_id=d.id AND
                instr(casefold(i.value),?))
            OR EXISTS(SELECT 1 FROM metadata_tags m WHERE m.disc_id=d.id AND
                m.name IN ('ISRC','BARCODE','UPC','CATALOGNUMBER') AND
                instr(casefold(m.value),?)))""")
        parameters = (query.text.strip().casefold(),) * 4
    if query.filter == LibraryFilter.MISSING_METADATA:
        conditions.append("""(trim(coalesce(d.title,''))='' OR
            trim(coalesce(d.artist,''))='' OR
            NOT EXISTS(SELECT 1 FROM tracks t WHERE t.disc_id=d.id) OR
            EXISTS(SELECT 1 FROM tracks t WHERE t.disc_id=d.id AND
                   trim(coalesce(t.title,''))=''))""")
    elif query.filter == LibraryFilter.MISSING_ARTWORK:
        conditions.append(
            "NOT EXISTS(SELECT 1 FROM disc_artwork a WHERE a.disc_id=d.id)"
        )
    elif query.filter == LibraryFilter.DUPLICATES:
        conditions.append("""d.toc_hash IS NOT NULL AND EXISTS(
            SELECT 1 FROM discs other WHERE other.toc_hash=d.toc_hash
            AND other.id<>d.id)""")
    return " AND ".join(conditions) or "1", parameters


def search_library(
    library: Library,
    query: LibraryQuery,
    cancel: CancellationToken,
    *,
    offset: int = 0,
    limit: int = 200,
) -> LibraryPage:
    if offset < 0 or not 1 <= limit <= 1000:
        raise ValueError("Invalid library page")
    where, parameters = _where(query)
    with library._connection() as db:
        db.create_function("casefold", 1, str.casefold, deterministic=True)
        db.set_progress_handler(lambda: int(cancel.cancelled), 1000)
        try:
            cancel.check()
            db.execute("BEGIN")
            count = db.execute(
                f"SELECT count(*) FROM discs d WHERE {where}", parameters
            ).fetchone()[0]
            offset = min(offset, max(0, (count - 1) // limit * limit))
            rows = db.execute(
                f"""SELECT d.id,d.content_hash,d.artist,d.title,d.year,d.toc_hash,
                    (SELECT count(*) FROM tracks t WHERE t.disc_id=d.id) AS tracks,
                    EXISTS(SELECT 1 FROM disc_artwork a WHERE a.disc_id=d.id) AS art
                    FROM discs d WHERE {where}
                    ORDER BY casefold(coalesce(d.{query.sort},'')),d.id
                    LIMIT ? OFFSET ?""",
                (*parameters, limit, offset),
            ).fetchall()
            cancel.check()
        except sqlite3.OperationalError:
            cancel.check()
            raise
    return LibraryPage(
        rows=tuple(
            LibraryRow(
                identifier=row["id"],
                content_hash=row["content_hash"],
                artist=row["artist"] or "",
                title=row["title"] or "",
                year=row["year"] or "",
                tracks=row["tracks"],
                artwork=bool(row["art"]),
                toc_hash=row["toc_hash"],
            )
            for row in rows
        ),
        count=count,
        offset=offset,
    )


def delete_records(
    library: Library, selected: tuple[LibraryRow, ...], cancel: CancellationToken
) -> int:
    """Delete the reviewed selection atomically, including its lookup jobs."""
    with library._connection() as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            for row in selected:
                cancel.check()
                deleted = db.execute(
                    "DELETE FROM discs WHERE id=? AND content_hash=?",
                    (row.identifier, row.content_hash),
                ).rowcount
                if deleted != 1:
                    raise StalePreviewError(
                        "A selected disc changed; refresh the library before deleting"
                    )
            db.execute(
                "DELETE FROM artwork WHERE digest NOT IN "
                "(SELECT digest FROM disc_artwork)"
            )
            cancel.check()
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return len(selected)
