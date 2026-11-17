"""Decode MMC format-5 CD-Text without combining its language blocks."""

from dataclasses import dataclass

from .cdtext_fields import decode_fields
from .cdtext_packs import decode_response, validate_block


@dataclass(frozen=True, slots=True)
class TextField:
    track: int
    name: str
    value: str


@dataclass(frozen=True, slots=True)
class DiscTextBlock:
    number: int
    language: int
    fields: tuple[TextField, ...]
    encoding: int = 0


@dataclass(frozen=True, slots=True)
class DiscTextResult:
    blocks: tuple[DiscTextBlock, ...]
    issues: tuple[str, ...]


def parse_cd_text(
    response: bytes,
    track_numbers: tuple[int, ...],
) -> DiscTextResult:
    """Raise for invalid framing; isolate errors in individual language blocks.

    The caller supplies all TOC tracks, including data tracks. The text's own
    track range may describe only one session. Binary TOC packs never replace
    the independently acquired disc layout.
    """
    if (
        not track_numbers
        or tuple(sorted(set(track_numbers))) != track_numbers
        or any(
            type(number) is not int or not 1 <= number <= 99 for number in track_numbers
        )
    ):
        raise ValueError("CD-Text requires ordered, unique TOC track numbers")

    groups, issues = decode_response(response)
    blocks: list[DiscTextBlock] = []
    for number, packs in sorted(groups.items()):
        try:
            block = validate_block(number, packs, track_numbers)
            values, warnings = decode_fields(block)
            fields = tuple(
                TextField(track, name, value) for track, name, value in values
            )
            blocks.append(
                DiscTextBlock(
                    number=number,
                    language=block.language,
                    fields=fields,
                    encoding=block.encoding,
                )
            )
            issues.extend(f"CD-Text block {number}: {warning}" for warning in warnings)
        except ValueError as error:
            issues.append(f"CD-Text block {number}: {error}")

    return DiscTextResult(blocks=tuple(blocks), issues=tuple(issues))
