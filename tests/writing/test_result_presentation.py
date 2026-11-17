"""Completion messages distinguish burned discs from failed read-back checks."""

from pathlib import Path
from typing import Never

import pytest
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.demo.writing import CONDITIONS

from .test_import_ui import writer
from .test_preparation import wave_file


@pytest.mark.parametrize(
    "verification,heading",
    [
        ("Mismatched", "Disc written; read-back did not match"),
        ("Failed", "Disc written; read-back failed"),
        ("Cancelled", "Disc written; read-back cancelled"),
    ],
)
def test_written_disc_with_unsuccessful_read_back_shows_warning(
    qtbot: QtBot,
    tmp_path: Path,
    verification: str,
    heading: str,
) -> None:
    source = tmp_path / "audio.wav"
    wave_file(source, 8 * 44100)
    window, backend = writer(qtbot, tmp_path)
    if verification == "Mismatched":
        backend.insert(CONDITIONS[1], CancellationToken())
        window._media(backend.media)
    else:

        def unavailable(_identifier: str, _cancel: CancellationToken) -> Never:
            if verification == "Cancelled":
                raise JobCancelled()
            raise OSError("Could not read the written disc")

        window.service.load_drive = unavailable
    window.set_project(open_files((source,), CancellationToken()))
    window.write_layout.click()
    window.write.click()
    qtbot.waitUntil(lambda: not window.busy, timeout=15000)

    result = window.last_result
    assert result is not None and result.written
    assert result.verification_status == verification
    assert window.status.text().startswith(f"Written\nRead-back: {verification}")
    prompt = window.write_progress.result_prompt
    assert prompt.isVisible() and not window.write_progress.isVisible()
    assert prompt.icon() == QMessageBox.Icon.Warning
    assert prompt.text() == heading
    assert "success" not in prompt.text().lower()
    prompt.accept()


def test_successful_simulation_has_an_informational_completion(
    qtbot: QtBot, tmp_path: Path
) -> None:
    source = tmp_path / "audio.wav"
    wave_file(source, 8 * 44100)
    window, backend = writer(qtbot, tmp_path)
    window.set_project(open_files((source,), CancellationToken()))
    window.simulate.setChecked(True)
    window.write_layout.click()
    window.write.click()
    qtbot.waitUntil(lambda: not window.busy, timeout=15000)

    result = window.last_result
    assert result is not None and result.simulated and not result.written
    assert backend.media.blank
    prompt = window.write_progress.result_prompt
    assert prompt.isVisible() and not window.write_progress.isVisible()
    assert prompt.icon() == QMessageBox.Icon.Information
    assert prompt.text() == "Test write successfully finished"
    assert not prompt.informativeText()
    prompt.accept()
