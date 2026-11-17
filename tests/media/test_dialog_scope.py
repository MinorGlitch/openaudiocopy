"""Disc removal invalidates live-disc operations, not saved-file work."""

from pathlib import Path
from threading import Event

import pytest
from PySide6.QtWidgets import QDialog, QFileDialog
from pytestqt.qtbot import QtBot
from splitting.test_split import write_audio

from openaudiocopy.application.comparison import FileComparison
from openaudiocopy.core.comparison.model import CompareOptions
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.ui.workflows import compare_audio
from openaudiocopy.ui.workflows.compare_audio import CompareAudioDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineResultsDialog

from .test_ui import poll, window_for


def test_removal_does_not_cancel_a_saved_file_comparison(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = Event(), Event()
    original = compare_audio.compare_files

    def compare(
        first: Path,
        second: Path,
        options: CompareOptions,
        cancel: CancellationToken,
        progress: object,
    ) -> FileComparison:
        entered.set()
        while not release.is_set():
            cancel.wait(0.01)
        return original(first, second, options, cancel)

    monkeypatch.setattr(compare_audio, "compare_files", compare)
    files = (tmp_path / "first.wav", tmp_path / "second.wav")
    for path in files:
        write_audio(path, b"\x01\x02\x03\x04" * 2000)
    choices = iter(files)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *args: (str(next(choices)), "")
    )
    window = window_for(qtbot, tmp_path)
    workspace = window.controller.virtual_workspace
    assert workspace is not None
    try:
        window.controller.execute("compare_wavs")
        dialog = window.active_dialog
        assert isinstance(dialog, CompareAudioDialog)
        qtbot.waitUntil(entered.is_set)
        workspace.backend.simulate_media_change("remove")
        poll(qtbot, window)

        assert window.controller.audio_drive is None
        assert window.active_dialog is dialog and dialog.isVisible()
        assert dialog.busy and not dialog._closing
        release.set()
        qtbot.waitUntil(lambda: dialog.comparison is not None)
        assert dialog.comparison is not None and dialog.comparison.exact.identical
        assert window.active_dialog is dialog
        dialog.reject()
    finally:
        release.set()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_automatic_eject_keeps_completed_results_open(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    controller = window.controller
    workspace = controller.virtual_workspace
    assert workspace is not None
    try:
        controller.settings.update(
            {
                "general/eject": True,
                "general/show_status": True,
                "drive/extraction/mode": "burst",
            }
        )
        window.model.check_all(False)
        window.model.tracks[0].checked = True
        destination = tmp_path / "output"
        destination.mkdir()
        progress = controller.start_extraction(destination)
        qtbot.waitUntil(lambda: progress.job_result is not None, timeout=15000)
        result = progress.job_result
        assert result is not None and result.phase == JobPhase.COMPLETED
        assert workspace.backend.removed
        published = {output.path: output.path.read_bytes() for output in result.outputs}
        assert published

        progress.accept()
        qtbot.waitUntil(lambda: isinstance(window.active_dialog, EngineResultsDialog))
        results = window.active_dialog
        assert isinstance(results, EngineResultsDialog)
        poll(qtbot, window)

        assert controller.audio_drive is None
        assert window.active_dialog is results and results.isVisible()
        assert all(path.read_bytes() == data for path, data in published.items())
        results.reject()
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_dialog_invalidation_matches_the_insertion_and_survives_replacement(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window = window_for(qtbot, tmp_path)
    try:
        first = QDialog(window)
        window.show_dialog(first, media_id="old")
        window.disc_removed("other")
        assert window.active_dialog is first and first.isVisible()

        replacement = QDialog(window)
        window.show_dialog(replacement)
        first.reject()
        window.disc_removed("old")
        assert window.active_dialog is replacement and replacement.isVisible()
        replacement.reject()
        assert window.active_dialog is None
    finally:
        window.close()
