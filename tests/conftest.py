"""Keep automatic extraction-history writes inside each test's temporary data."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_extraction_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "openaudiocopy.ui.persistence_controller.library_directory",
        lambda: tmp_path / "app-data",
    )
