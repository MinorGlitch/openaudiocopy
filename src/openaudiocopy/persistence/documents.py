"""Shared identity and field validation for native JSON documents."""

from importlib.metadata import version
from typing import Any


def document_header(kind: str) -> dict[str, Any]:
    return {"format": f"openaudiocopy-{kind}", "version": 1}


def report_header(kind: str) -> dict[str, Any]:
    return {
        **document_header(kind),
        "writer": {"name": "OpenAudioCopy", "version": version("openaudiocopy")},
    }


def require_document(value: object, kind: str, *, fields: set[str]) -> None:
    if (
        not isinstance(value, dict)
        or set(value) != fields | {"format", "version"}
        or value["format"] != f"openaudiocopy-{kind}"
        or type(value["version"]) is not int
        or value["version"] < 1
    ):
        raise ValueError(f"Invalid {kind} document")
