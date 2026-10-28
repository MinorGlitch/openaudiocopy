"""Small bounded JSON field readers for external metadata adapters."""

import json
from typing import Any
from uuid import UUID


def document(data: bytes) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except (ValueError, RecursionError, UnicodeError) as error:
        raise ValueError("Invalid metadata JSON") from error
    return object_value(value)


def object_value(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError("Expected a metadata object")
    return value


def items(value: object, maximum: int = 1000) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise ValueError("Invalid metadata list")
    return value


def text(value: object, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str) or len(value) > 8192 or "\0" in value:
        raise ValueError("Invalid metadata text")
    return value


def number(value: object, maximum: int = 9999) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError("Invalid metadata position or count")
    return value


def mbid(value: object) -> str:
    identifier = text(value)
    try:
        return str(UUID(identifier))
    except ValueError as error:
        raise ValueError("Invalid MusicBrainz identifier") from error
