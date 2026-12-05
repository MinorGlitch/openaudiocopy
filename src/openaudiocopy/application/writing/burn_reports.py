"""OAC's own burns of EAC's offset test CD, read from its write reports.

A test CD measures the combined read/write offset when it was burned with no
write offset, and the reader's own read offset when it was burned with the
writer's correct one. OAC keeps a report of every burn, so for a test CD it
burned itself it knows which.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from openaudiocopy.core.writing.offset_test_disc import DISC_NAME

# Reports are small; a larger file is not one of OAC's.
MAX_REPORT_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class OffsetTestBurn:
    recorder: str
    write_offset: int
    started_at: str


def _burn(path: Path) -> OffsetTestBurn | None:
    try:
        if path.stat().st_size > MAX_REPORT_BYTES:
            return None
        report = json.loads(path.read_text(encoding="utf-8"))
        written = (
            report["project"]["title"] == DISC_NAME
            and report["options"]["simulate"] is False
            and report["result"]["status"] == "Written"
        )
        offset = report["options"]["write_offset"]
        recorder = report["media"]["recorder"]["identifier"]
        started = report["started_at"]
    except OSError, ValueError, KeyError, TypeError:
        return None
    if not written or type(offset) is not int or not isinstance(recorder, str):
        return None
    return OffsetTestBurn(recorder, offset, str(started))


def offset_test_burns(directory: Path) -> tuple[OffsetTestBurn, ...]:
    """Every offset test CD OAC burned, oldest first."""
    try:
        paths = sorted(directory.glob("write-*.json"))
    except OSError:
        return ()
    burns = (_burn(path) for path in paths)
    return tuple(
        sorted((burn for burn in burns if burn), key=lambda burn: burn.started_at)
    )


def burned_with(burns: tuple[OffsetTestBurn, ...], recorder: str) -> int | None:
    """The write offset OAC burned this drive's test CDs with, when they agree.

    With several burns at different write offsets the disc in the drive could
    be any of them, so none is assumed.
    """
    offsets = {burn.write_offset for burn in burns if burn.recorder == recorder}
    return offsets.pop() if len(offsets) == 1 else None
