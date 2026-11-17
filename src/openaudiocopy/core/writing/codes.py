"""Resolve display forms, then check codes only when they will be written."""

import re
from typing import TYPE_CHECKING

from openaudiocopy.core.disc_metadata.identifiers import valid_catalog, valid_isrc

if TYPE_CHECKING:
    from .model import DiscProject


def normalize_catalog(value: str) -> str:
    value = value.strip()
    if re.fullmatch(r"[0-9]{12}", value):
        return "0" + value
    return value


def normalize_isrc(value: str) -> str:
    value = value.strip()
    display = re.fullmatch(
        r"(?:ISRC\s+)?([A-Za-z]{2})-([A-Za-z0-9]{3})-([0-9]{2})-([0-9]{5})",
        value,
        re.IGNORECASE,
    )
    if display:
        return "".join(display.groups()).upper()
    if valid_isrc(value):
        return value.upper()
    return value


def code_issues(project: DiscProject) -> tuple[str, ...]:
    issues = []
    if project.catalog and not valid_catalog(project.catalog):
        issues.append("Edit the MCN or turn off Write MCN / ISRC.")
    for number, track in enumerate(project.tracks, 1):
        if track.isrc and not valid_isrc(track.isrc):
            issues.append(
                f"Track {number:02d}: edit the ISRC or turn off Write MCN / ISRC."
            )
    return tuple(issues)


def validate_codes(project: DiscProject) -> None:
    issues = code_issues(project)
    if issues:
        raise ValueError("\n".join(issues))
