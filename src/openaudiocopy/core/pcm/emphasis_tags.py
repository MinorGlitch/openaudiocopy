"""Represent playback correction without confusing it with saved sample changes.

PRE_EMPHASIS is the conventional single-state field. A mixed image needs exact
sample intervals, which ordinary CUE times cannot represent after trimming.
OAC_EMPHASIS_RANGES preserves those intervals for OAC; external players may ignore it.
"""

import json
from dataclasses import replace

from openaudiocopy.core.models.emphasis import (
    Emphasis,
    EmphasisRegion,
    merge_regions,
    validate_regions,
)
from openaudiocopy.core.models.encoding import AudioTags
from openaudiocopy.core.models.tags import overlay_tags

EMPHASIS_FIELDS = frozenset({"PRE_EMPHASIS", "DEEMPHASIS", "OAC_EMPHASIS_RANGES"})


def regions_from_tags(tags: AudioTags, frames: int) -> tuple[EmphasisRegion, ...]:
    fields: dict[str, list[str]] = {}
    for name, value in tags.values:
        if name.upper() in EMPHASIS_FIELDS:
            fields.setdefault(name.upper(), []).append(value)
    if "OAC_EMPHASIS_RANGES" in fields:
        values = fields["OAC_EMPHASIS_RANGES"]
        try:
            if len(set(values)) != 1:
                raise ValueError("Conflicting pre-emphasis maps")
            rows = json.loads(values[0])
            if not isinstance(rows, list) or len(rows) > 4096:
                raise ValueError("Invalid pre-emphasis map")
            regions = tuple(
                EmphasisRegion(start, end, Emphasis(state))
                for start, end, state in rows
            )
            validate_regions(regions, frames)
            if not regions:
                raise ValueError("Empty pre-emphasis map")
            declarations = tuple(
                pair
                for pair in tags.values
                if pair[0].upper() in ("PRE_EMPHASIS", "DEEMPHASIS")
            )
            if declarations:
                declared = regions_from_tags(AudioTags(declarations), frames)[0].status
                regions = tuple(
                    r if r.status == declared else replace(r, status=Emphasis.CONFLICT)
                    for r in regions
                )
            return regions
        except (TypeError, ValueError) as error:
            raise ValueError("Invalid saved pre-emphasis intervals") from error

    flags = set()
    for value in fields.get("PRE_EMPHASIS", ()):
        flag = value.strip().lower()
        if flag in ("1", "yes", "true", "on", "present"):
            flags.add(Emphasis.PRESENT)
        elif flag in ("0", "no", "false", "off", "absent"):
            flags.add(Emphasis.ABSENT)
        elif flag in ("unknown", "conflict"):
            flags.add(Emphasis(flag))
        else:
            flags.add(Emphasis.UNKNOWN)
    corrected = fields.get("DEEMPHASIS", ())
    if corrected:
        if any(v != "50/15us" for v in corrected) or Emphasis.PRESENT in flags:
            flags = {Emphasis.CONFLICT}
        else:
            flags = {Emphasis.CORRECTED}
    status = Emphasis.UNKNOWN
    if len(flags) == 1:
        status = next(iter(flags))
    elif flags:
        status = Emphasis.CONFLICT
    return (EmphasisRegion(0, frames, status),) if frames else ()


def with_emphasis(tags: AudioTags, regions: tuple[EmphasisRegion, ...]) -> AudioTags:
    if not regions:
        return tags
    regions = merge_regions(regions)
    values = tuple(
        pair for pair in tags.values if pair[0].upper() not in EMPHASIS_FIELDS
    )
    states = {region.status for region in regions}
    if len(states) == 1:
        status = next(iter(states))
        value = {
            Emphasis.PRESENT: "1",
            Emphasis.ABSENT: "0",
            Emphasis.CORRECTED: "0",
        }.get(status, status.value)
        extra = (("PRE_EMPHASIS", value),)
        if status == Emphasis.CORRECTED:
            extra += (("DEEMPHASIS", "50/15us"),)
    else:
        document = json.dumps(
            [(r.start, r.end, r.status.value) for r in regions], separators=(",", ":")
        )
        extra = (("OAC_EMPHASIS_RANGES", document),)
    return replace(tags, values=overlay_tags(values, extra))


def corrected_regions(
    regions: tuple[EmphasisRegion, ...],
) -> tuple[EmphasisRegion, ...]:
    return merge_regions(
        tuple(
            replace(r, status=Emphasis.CORRECTED) if r.status == Emphasis.PRESENT else r
            for r in regions
        )
    )
