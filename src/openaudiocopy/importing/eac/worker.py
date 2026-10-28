"""Process entry point. Native SQLCE code is loaded only after applying limits."""

import json
import sys
from dataclasses import asdict
from pathlib import Path

from openaudiocopy.importing.limits import (
    MAX_LOB_BYTES,
    MAX_OUTPUT_BYTES,
    MAX_ROWS,
    apply_worker_limits,
)
from openaudiocopy.importing.model import ImportNote
from openaudiocopy.importing.transport import encode_record

from .records import Cell, convert_row


def run(source: Path, destination: Path) -> None:
    from sqlce import EncryptionMode, FormatVersion, LazyLob, SqlceDatabase

    if SqlceDatabase.get_format_version_from_file(str(source)) not in (
        FormatVersion.SQLCE_35,
        FormatVersion.SQLCE_35_SP2,
    ):
        raise ValueError("Only SQLCE 3.5 databases are supported")

    if SqlceDatabase.get_encryption_mode_from_file(str(source)) != EncryptionMode.NONE:
        raise ValueError("Encrypted databases are unsupported")

    database = SqlceDatabase(str(source))
    tables = set(database.list_tables())
    if not {"CDData", "CDQueue"} <= tables:
        raise ValueError("This is not a supported EAC library")

    notes: set[ImportNote] = set()
    count = size = 0

    with (destination / "records.jsonl").open("wb") as output:
        for table in ("CDData", "CDQueue"):
            columns = {
                column.name: column.type_name.lower()
                for column in database.table_schema(table)
            }
            if not {"cddbid", "numtracks", "leadout", "startpos"} <= columns.keys():
                raise ValueError("Incomplete EAC database schema")

            declared = database.row_count(table)
            if declared < 0 or count + declared > MAX_ROWS:
                raise ValueError("Database exceeds the import row limit")

            actual = 0

            for raw in database.iterate_table(table):
                row: dict[str, Cell] = {}

                for key, value in raw.items():
                    if isinstance(value, LazyLob):
                        length = 0

                        for chunk in value.read_chunks():
                            length += len(chunk)

                            if length > MAX_LOB_BYTES:
                                raise ValueError(
                                    "Database field exceeds the import size limit"
                                )

                        value = value.read()

                    if isinstance(value, bool) or not isinstance(
                        value, (str, int, bytes, type(None))
                    ):
                        raise ValueError("Unsupported EAC database field type")

                    if isinstance(value, (str, bytes)) and len(value) > MAX_LOB_BYTES:
                        raise ValueError("Database field exceeds the import size limit")

                    row[key] = value

                record, record_notes = convert_row(row)
                notes.update(record_notes)
                line = (encode_record(record) + "\n").encode("utf-8")
                size += len(line)

                if size > MAX_OUTPUT_BYTES or count >= MAX_ROWS:
                    raise ValueError("Decoded database exceeds the import size limit")

                output.write(line)
                count += 1
                actual += 1

            if actual != declared:
                raise ValueError("Database row count does not match the catalog")

    for table in ("CompressedFiles", "CompressionQueue"):
        if table in tables and database.row_count(table):
            notes.add(
                ImportNote(
                    table,
                    "Historical file cache and pending jobs are omitted; "
                    "nothing is executed.",
                )
            )

    summary = {
        "count": count,
        "notes": [
            asdict(note) for note in sorted(notes, key=lambda n: (n.field, n.message))
        ],
    }

    (destination / "complete.json").write_text(json.dumps(summary), encoding="utf-8")


def main() -> int:
    if len(sys.argv) != 3:
        return 2

    destination = Path(sys.argv[2])

    try:
        job = apply_worker_limits()
        run(Path(sys.argv[1]), destination)
        del job
    except ValueError as error:
        (destination / "error.txt").write_text(str(error)[:1000], encoding="utf-8")
        return 1
    except Exception:
        (destination / "error.txt").write_text(
            "The isolated database reader could not read this file.", encoding="utf-8"
        )
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
