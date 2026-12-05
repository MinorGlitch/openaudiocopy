"""What label printing remembers: each printer's alignment and used labels.

Both are kept as JSON text in a setting. Text that does not read as
expected is treated as nothing saved, so a damaged value never stops
printing.
"""

import json
from dataclasses import dataclass

# A printer that prints further off than this needs servicing, not alignment.
MAX_ALIGNMENT = 10.0


@dataclass(frozen=True, slots=True)
class Alignment:
    """How far to move the print, in millimetres, so it lands where intended.

    Positive x moves it right, positive y down.
    """

    x: float = 0.0
    y: float = 0.0

    def __post_init__(self) -> None:
        if any(abs(value) > MAX_ALIGNMENT for value in (self.x, self.y)):
            raise ValueError(f"Alignment is limited to {MAX_ALIGNMENT:g} mm")


def alignment(saved: str, printer: str, target: str) -> Alignment:
    """The alignment saved for a printer and what it prints on."""
    entry = _object(saved).get(_alignment_key(printer, target))
    if not isinstance(entry, list) or len(entry) != 2:
        return Alignment()
    try:
        return Alignment(float(entry[0]), float(entry[1]))
    except TypeError, ValueError:
        return Alignment()


def with_alignment(saved: str, printer: str, target: str, value: Alignment) -> str:
    entries = _object(saved)
    entries[_alignment_key(printer, target)] = [value.x, value.y]
    return json.dumps(entries, sort_keys=True)


def used_labels(saved: str, sheet: str) -> frozenset[int]:
    """The labels of the current sheet of a layout that were printed on."""
    entry = _object(saved).get(sheet)
    if not isinstance(entry, list):
        return frozenset()
    return frozenset(item for item in entry if type(item) is int and 0 <= item < 16)


def with_used_labels(saved: str, sheet: str, used: frozenset[int]) -> str:
    entries = _object(saved)
    if used:
        entries[sheet] = sorted(used)
    else:
        entries.pop(sheet, None)
    return json.dumps(entries, sort_keys=True)


def _alignment_key(printer: str, target: str) -> str:
    return f"{target}|{printer}"


def _object(saved: str) -> dict[str, object]:
    try:
        value = json.loads(saved) if saved else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
