"""Portable test identifiers and isolated application state."""

import hashlib
from pathlib import Path

import pytest


def pytest_make_parametrize_id(val: object) -> str | None:
    # Pytest exports test IDs in an environment variable. Full PCM buffers exceed
    # the Windows limit, so identify large byte fixtures by size and digest.
    if isinstance(val, bytes) and len(val) > 32:
        return f"bytes-{len(val)}-{hashlib.sha256(val).hexdigest()[:12]}"
    return None


@pytest.fixture(autouse=True)
def isolated_extraction_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "openaudiocopy.ui.persistence_controller.library_directory",
        lambda: tmp_path / "app-data",
    )
