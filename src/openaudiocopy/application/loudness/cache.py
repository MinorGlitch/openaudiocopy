"""Reusable complete scans keyed by file content, never by filename alone."""

import base64
import json
import sqlite3
from pathlib import Path

from openaudiocopy.core.loudness.model import Loudness


class ScanCache:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS replaygain2 "
            "(sha256 TEXT PRIMARY KEY, measurement TEXT NOT NULL)"
        )

    def get(self, digest: str) -> Loudness | None:
        row = self._db.execute(
            "SELECT measurement FROM replaygain2 WHERE sha256=?", (digest,)
        ).fetchone()
        if row is None:
            return None
        try:
            value = json.loads(row[0])
            if not isinstance(value, dict):
                return None
            # Older scans used separate playback ranges and did not establish
            # whole-file validity. They also may precede audible de-emphasis.
            if (
                value.get("complete_stream") is not True
                or value.get("deemphasis") != "50/15us"
            ):
                return None
            return Loudness(
                frames=value["frames"],
                peak=value["peak"],
                energies=base64.b64decode(value["energies"], validate=True),
            )
        except TypeError, ValueError, KeyError:
            return None

    def put(self, digest: str, value: Loudness) -> None:
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO replaygain2 VALUES (?, ?)",
                (
                    digest,
                    json.dumps(
                        dict(
                            complete_stream=True,
                            deemphasis="50/15us",
                            frames=value.frames,
                            peak=value.peak,
                            energies=base64.b64encode(value.energies).decode("ascii"),
                        ),
                        allow_nan=False,
                    ),
                ),
            )
            self._db.execute(
                "DELETE FROM replaygain2 WHERE rowid NOT IN "
                "(SELECT rowid FROM replaygain2 ORDER BY rowid DESC LIMIT 1000)"
            )

    def close(self) -> None:
        self._db.close()
