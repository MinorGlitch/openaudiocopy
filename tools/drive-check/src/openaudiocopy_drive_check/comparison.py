"""Compare this run with an exported report, so a regression stands out.

A test that passed in the earlier report and now fails, or is no longer
supported, has regressed; one that failed before and now passes is fixed.
Results compare fairly only on the same drive and disc, so the drive's
identity and the disc's table of contents are checked too.
"""

import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .model import Status

UNFAVOURABLE = (Status.FAILED, Status.NOT_SUPPORTED)


class Change(StrEnum):
    REGRESSED = "regressed"
    FIXED = "fixed"


@dataclass(frozen=True, slots=True)
class Baseline:
    """The results of an exported report."""

    created_at: str
    identity: object
    toc: object
    statuses: dict[str, Status]

    def change(self, key: str, current: Status) -> Change | None:
        previous = self.statuses.get(key)
        if previous == Status.PASSED and current in UNFAVOURABLE:
            return Change.REGRESSED
        if previous in UNFAVOURABLE and current == Status.PASSED:
            return Change.FIXED
        return None

    def mismatch(self, identity: object, toc: object) -> str:
        """Why the report may not compare with this run, or an empty string."""
        if identity != self.identity:
            return "The report was made with another drive or firmware."
        if toc != self.toc:
            return "The report was made with another disc."
        return ""


def load_baseline(path: Path) -> Baseline:
    """Read a report Export report wrote; a malformed one raises ValueError."""
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        drive = report["drive"]
        statuses = {
            str(test["key"]): Status(test["status"]) for test in report["tests"]
        }
        return Baseline(
            created_at=str(report.get("created_at", "")),
            identity=drive.get("identity"),
            toc=drive.get("toc"),
            statuses=statuses,
        )
    except (OSError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"This is not a Drive Check report: {error}") from error
