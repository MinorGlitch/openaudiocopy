"""Portable test identifiers and isolated application state."""

import hashlib
import time
from collections.abc import Generator
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QWidget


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


def _finish_closing(widget: QWidget) -> None:
    widget.close()
    deadline = time.monotonic() + 5

    # processEvents leaves deferred deletions pending, unlike a nested event loop.
    while widget.isVisible() and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.005)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    # pytest-qt closes each registered widget and schedules its deletion in the
    # same step. A window that defers closing until its worker threads stop would
    # be deleted with a thread still running, which aborts the process.
    for reference, before_close in getattr(item, "qt_widgets", ()):
        widget = reference()
        if widget is not None and before_close is None and widget.isVisible():
            _finish_closing(widget)

    return (yield)
