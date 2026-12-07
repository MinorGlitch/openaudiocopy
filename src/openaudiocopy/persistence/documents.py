"""Shared identity and field validation for native JSON documents."""

from typing import Any

from openaudiocopy.core.release import installed_version


def document_header(kind: str) -> dict[str, Any]:
    return {"format": f"openaudiocopy-{kind}", "version": 1}


def report_header(kind: str) -> dict[str, Any]:
    return {
        **document_header(kind),
        "writer": {"name": "OpenAudioCopy", "version": installed_version()},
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
