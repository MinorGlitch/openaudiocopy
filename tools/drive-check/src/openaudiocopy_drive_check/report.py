"""Export the results as Markdown and JSON, to compare drives and platforms.

Reports are shared, so they never name the user: home and temporary folders
and the account name in any path are replaced before anything is written.
"""

import getpass
import json
import re
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from .model import DriveTestResult

REPORT_FORMAT = 1


class PathScrubber:
    """Replaces the user's folders and account name in text."""

    def __init__(
        self,
        home: Path | None = None,
        temp: Path | None = None,
        user: str | None = None,
    ) -> None:
        home = home if home is not None else Path.home()
        temp = temp if temp is not None else Path(tempfile.gettempdir())
        replacements: dict[str, str] = {}
        # Longer folders first, so a temp folder inside home keeps its name.
        for folder, name in ((temp, "<temp>"), (home, "~")):
            for spelling in self._spellings(folder):
                replacements.setdefault(spelling, name)
        self._folders = sorted(replacements.items(), key=lambda item: -len(item[0]))

        if user is None:
            try:
                user = getpass.getuser()
            except OSError, KeyError, ImportError:
                user = ""
        # The account name only where it is a whole path component.
        self._user = None
        if user:
            self._user = re.compile(
                rf"(?<=[\\/]){re.escape(user)}(?=[\\/]|$)", re.IGNORECASE
            )

    @staticmethod
    def _spellings(folder: Path) -> set[str]:
        spellings = {str(folder), folder.as_posix()}
        try:
            resolved = folder.resolve()
        except OSError:
            resolved = folder
        spellings |= {str(resolved), resolved.as_posix()}
        return {spelling for spelling in spellings if len(spelling) > 1}

    def text(self, value: str) -> str:
        for folder, name in self._folders:
            value = value.replace(folder, name)
        if self._user is not None:
            value = self._user.sub("<user>", value)
        return value

    def value(self, value: object) -> object:
        """Scrub every string in a JSON-like value, keys included."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, Path):
            return self.text(str(value))
        if isinstance(value, Mapping):
            return {
                self.text(str(key)): self.value(item) for key, item in value.items()
            }
        if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
            return [self.value(item) for item in value]
        if value is None or isinstance(value, bool | int | float):
            return value
        return self.text(str(value))


def build_report(
    records: Sequence[DriveTestResult],
    *,
    system: Mapping[str, object],
    drive: Mapping[str, object],
    log: Sequence[str],
    online: bool,
    scrubber: PathScrubber | None = None,
) -> dict[str, object]:
    scrubber = scrubber or PathScrubber()
    report = {
        "format": REPORT_FORMAT,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "system": dict(system),
        "drive": dict(drive),
        "online_lookups": online,
        "tests": [
            {
                "key": record.test.key,
                "group": record.test.group.value,
                "name": record.test.name,
                "safety": record.test.safety.value,
                "status": record.outcome.status.value,
                "detail": record.outcome.detail,
                "seconds": (
                    round(record.seconds, 3) if record.seconds is not None else None
                ),
                "facts": dict(record.outcome.facts),
            }
            for record in records
        ],
        "log": list(log),
    }
    scrubbed = scrubber.value(report)
    assert isinstance(scrubbed, dict)
    return scrubbed


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def markdown(report: Mapping[str, object]) -> str:
    system = report["system"]
    drive = report["drive"]
    tests = report["tests"]
    assert isinstance(system, Mapping) and isinstance(drive, Mapping)
    assert isinstance(tests, Sequence)

    lines = [
        "# OpenAudioCopy Drive Check report",
        "",
        f"Created {report['created_at']}. Online lookups: "
        f"{'on' if report['online_lookups'] else 'off'}.",
        "",
        "## System",
        "",
        *(f"- {name}: {value}" for name, value in system.items()),
        "",
        "## Drive",
        "",
    ]
    for name, value in drive.items():
        if name == "toc" and isinstance(value, Mapping):
            continue
        lines.append(f"- {name}: {value}")

    toc = drive.get("toc")
    if isinstance(toc, Mapping):
        lines += [
            f"- lead-out: {toc.get('lead_out')}, sessions: {toc.get('sessions')}",
            "",
            "| Track | Kind | Start | End |",
            "| ---: | --- | ---: | ---: |",
        ]
        tracks = toc.get("tracks")
        for track in tracks if isinstance(tracks, Sequence) else ():
            assert isinstance(track, Mapping)
            lines.append(
                f"| {track['number']} | {track['kind']} | {track['start']} "
                f"| {track['end']} |"
            )

    lines += [
        "",
        "## Tests",
        "",
        "| Group | Test | Safety | Status | Detail | Seconds |",
        "| --- | --- | --- | --- | --- | ---: |",
    ]
    for test in tests:
        assert isinstance(test, Mapping)
        seconds = test["seconds"]
        lines.append(
            "| "
            + " | ".join(
                _cell(value)
                for value in (
                    test["group"],
                    test["name"],
                    test["safety"],
                    test["status"],
                    test["detail"],
                    f"{seconds:.1f}" if isinstance(seconds, float | int) else "",
                )
            )
            + " |"
        )

    log = report.get("log")
    if isinstance(log, Sequence) and log:
        lines += ["", "## Log", "", "```", *(str(line) for line in log), "```"]
    return "\n".join(lines) + "\n"


def write_report(base: Path, report: Mapping[str, object]) -> tuple[Path, Path]:
    """Write `base`.md and `base`.json; returns both paths."""
    if base.suffix.lower() in (".md", ".json"):
        base = base.with_suffix("")
    markdown_path = base.with_name(f"{base.name}.md")
    json_path = base.with_name(f"{base.name}.json")
    markdown_path.write_text(markdown(report), encoding="utf-8")
    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return markdown_path, json_path
