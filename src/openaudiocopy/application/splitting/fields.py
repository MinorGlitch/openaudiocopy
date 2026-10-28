"""Normalize each metadata source before resolving precedence between sources."""

from openaudiocopy.core.models.tags import TagValues

_ALIASES = {"YEAR": "DATE", "TOTALDISCS": "DISCTOTAL"}


def normalize_fields(tags: TagValues) -> TagValues:
    # Prefer an explicit canonical spelling within a source. In particular,
    # DATE may contain a full date while YEAR contains only its year.
    present = {key for key, _ in tags}
    normalized = tuple(
        (_ALIASES.get(key, key), value)
        for key, value in tags
        if key not in _ALIASES or _ALIASES[key] not in present
    )

    fields = []
    combined_totals = []
    for key, value in normalized:
        if key == "DISCNUMBER" and "/" in value:
            number, total = value.split("/", 1)
            fields.append((key, number))
            combined_totals.append(total)
        else:
            fields.append((key, value))

    explicit_totals = tuple(value for key, value in fields if key == "DISCTOTAL")
    if explicit_totals:
        if combined_totals and any(
            explicit and explicit != combined
            for explicit in explicit_totals
            for combined in combined_totals
        ):
            raise ValueError("Source disc totals disagree")
    else:
        fields.extend(("DISCTOTAL", total) for total in combined_totals)
    return tuple(fields)
