"""Shared syntax and size constraints for CUE input and generated sheets."""

from collections.abc import Iterable

from openaudiocopy.core.disc_metadata.identifiers import (
    valid_catalog as valid_catalog,
)
from openaudiocopy.core.disc_metadata.identifiers import (
    valid_isrc as valid_isrc,
)

MAX_CUE_BYTES = 4 * 1024 * 1024
MAX_CUE_LINES = 40000
MAX_CUE_LINE_CHARS = 8192


def validate_size(size: int) -> None:
    if not 0 < size <= MAX_CUE_BYTES:
        raise ValueError(f"CUE sheets must contain 1–{MAX_CUE_BYTES} bytes")


def validate_lines(lines: Iterable[str]) -> None:
    for number, line in enumerate(lines, 1):
        if number > MAX_CUE_LINES:
            raise ValueError(f"CUE sheet exceeds {MAX_CUE_LINES} lines")
        if len(line) > MAX_CUE_LINE_CHARS:
            raise ValueError(
                f"CUE line {number} exceeds {MAX_CUE_LINE_CHARS} characters"
            )
