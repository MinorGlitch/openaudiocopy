"""Remember the preceding disc's final display number within one workspace."""

import json
from pathlib import Path

from openaudiocopy.persistence.documents import document_header, require_document
from openaudiocopy.preferences.commit import save_group

MAX_FIRST_TRACK = 65535
MAX_LAST_TRACK = MAX_FIRST_TRACK + 98


class TrackNumbering:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.disc: str | None = None
        self.last: int | None = None
        self.previous: int | None = None
        self.error = ""

        try:
            with path.open("rb") as source:
                data = source.read(513)
            if len(data) > 512:
                raise ValueError("Track numbering history exceeds its size limit")
            record = json.loads(data)
            require_document(record, "track-numbering", fields={"last_track"})
            last = record["last_track"]
            if (
                record["version"] != 1
                or type(last) is not int
                or not 1 <= last <= MAX_LAST_TRACK
            ):
                raise ValueError("Invalid track numbering history")
            self.last = last
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as error:
            self.error = f"Could not load track numbering history: {error}"

    @property
    def next_number(self) -> int | None:
        if self.error or self.previous is None or self.previous >= MAX_FIRST_TRACK:
            return None
        return self.previous + 1

    def remember(self, disc: str, last: int) -> None:
        if not disc or type(last) is not int or not 1 <= last <= MAX_LAST_TRACK:
            raise ValueError("Invalid disc numbering")
        if self.error:
            return
        if last != self.last:
            record = {**document_header("track-numbering"), "last_track": last}
            try:
                save_group(((self.path, json.dumps(record).encode("utf-8")),))
            except OSError as error:
                self.error = f"Could not save track numbering history: {error}"
                return

        if disc != self.disc:
            self.previous = self.last
            self.disc = disc
        self.last = last
