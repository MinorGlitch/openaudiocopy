"""Stopping a disc that is being recorded always asks first."""

from collections.abc import Iterator
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import (
    PreparedDisc,
    Progress,
    WritableMedia,
    WriteCompletion,
    WriteOptions,
    WriteProgress,
    WriteStage,
)
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.ui.writing.dialogs import WriteProgressDialog
from openaudiocopy.ui.writing.window import WritingWindow

from .test_import_ui import writer
from .test_preparation import wave_file


@pytest.fixture
def progress_dialog(qtbot: QtBot) -> Iterator[tuple[WriteProgressDialog, list[str]]]:
    # The fixture keeps the parent window alive for the whole test.
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.show()
    dialog = WriteProgressDialog(parent)
    answers: list[str] = []
    dialog.cancel_requested.connect(lambda: answers.append("stop"))
    dialog.cancel_declined.connect(lambda: answers.append("continue"))
    yield dialog, answers


@pytest.mark.parametrize(
    "stage", [WriteStage.CHECKING, WriteStage.WRITING, WriteStage.FINALIZING]
)
def test_every_way_to_cancel_a_recording_disc_asks_first(
    progress_dialog: tuple[WriteProgressDialog, list[str]], stage: WriteStage
) -> None:
    dialog, answers = progress_dialog
    dialog.begin()
    dialog.update_progress(WriteProgress(stage, 10, 100, 1))

    # Cancel button, Escape and the close button each raise the question.
    for request in (dialog.cancel.click, dialog.reject, dialog.close):
        request()
        assert dialog.cancel_confirmation.isVisible()
        assert not answers and not dialog.stopping and dialog.running

        dialog.cancel_confirmation.reject()
        assert answers == ["continue"]
        assert not dialog.stopping and dialog.cancel.isEnabled()
        answers.clear()

    dialog.cancel.click()
    dialog.stop_writing.click()
    assert answers == ["stop"]
    assert dialog.stopping and not dialog.cancel.isEnabled()
    dialog.finish("Cancelled")


@pytest.mark.parametrize(
    "stage", [None, WriteStage.PREPARING, WriteStage.VERIFYING, WriteStage.ERASING]
)
def test_cancelling_outside_recording_needs_no_confirmation(
    progress_dialog: tuple[WriteProgressDialog, list[str]], stage: WriteStage | None
) -> None:
    dialog, answers = progress_dialog
    dialog.begin()
    if stage is not None:
        dialog.update_progress(WriteProgress(stage))

    dialog.cancel.click()
    assert not dialog.cancel_confirmation.isVisible()
    assert answers == ["stop"]

    # An erase cannot be interrupted, and the dialog does not pretend to stop it.
    if stage == WriteStage.ERASING:
        assert "cannot be interrupted" in dialog.status.text()
    else:
        assert dialog.status.text() == "Stopping…"
    dialog.finish("Cancelled")


def test_test_write_cancels_without_confirmation(
    progress_dialog: tuple[WriteProgressDialog, list[str]],
) -> None:
    dialog, answers = progress_dialog
    dialog.begin(simulated=True)
    dialog.update_progress(WriteProgress(WriteStage.WRITING, 10, 100, 1))

    dialog.cancel.click()
    assert not dialog.cancel_confirmation.isVisible()
    assert answers == ["stop"]
    dialog.finish("Cancelled")


def test_finished_job_withdraws_an_unanswered_question(
    progress_dialog: tuple[WriteProgressDialog, list[str]],
) -> None:
    dialog, answers = progress_dialog
    dialog.begin()
    dialog.update_progress(WriteProgress(WriteStage.FINALIZING))
    dialog.cancel.click()
    assert dialog.cancel_confirmation.isVisible()

    dialog.finish("Written", success=True, show_result=False)
    assert not dialog.cancel_confirmation.isVisible()
    assert not answers


class HeldRecorder:
    """Keeps the virtual recorder in its writing stage until the test releases it."""

    def __init__(self, backend: VirtualWriter) -> None:
        self.backend = backend
        self.recording = Event()
        self.release = Event()
        self.original = backend.write

    def write(
        self,
        media: WritableMedia,
        disc: PreparedDisc,
        options: WriteOptions,
        cancel: CancellationToken,
        progress: Progress,
    ) -> WriteCompletion:
        progress(WriteProgress(WriteStage.WRITING, 0, 1, 1))
        self.recording.set()
        while not self.release.is_set():
            cancel.wait(0.01)
            cancel.check()
        return self.original(media, disc, options, cancel, progress)


def recording_window(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[WritingWindow, HeldRecorder]:
    source = tmp_path / "audio.wav"
    wave_file(source, 8 * 44100)
    window, backend = writer(qtbot, tmp_path)
    held = HeldRecorder(backend)
    monkeypatch.setattr(backend, "write", held.write)
    window.set_project(open_files((source,), CancellationToken()))
    window.write_layout.click()
    window.write.click()
    qtbot.waitUntil(lambda: window.write_progress.recording, timeout=15000)
    assert held.recording.is_set()
    return window, held


def test_closing_the_window_while_recording_asks_and_can_continue(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, held = recording_window(qtbot, tmp_path, monkeypatch)

    window.close()
    assert window.write_progress.cancel_confirmation.isVisible()
    assert window.isVisible() and window.busy

    # Asking again, as a closing application does, does not stack questions.
    window.reject()
    window.write_progress.cancel_confirmation.reject()
    assert window.busy and not window.write_progress.stopping

    held.release.set()
    qtbot.waitUntil(lambda: window.last_result is not None, timeout=15000)
    assert window.last_result is not None
    assert window.last_result.written
    assert window.last_result.verification_status == "Matched"
    assert window.isVisible()


def test_closing_the_window_while_recording_stops_after_confirmation(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, held = recording_window(qtbot, tmp_path, monkeypatch)

    window.close()
    assert window.busy
    window.write_progress.stop_writing.click()

    qtbot.waitUntil(lambda: not window.busy and not window.isVisible(), timeout=15000)
    assert window.last_result is None
    assert not held.release.is_set()
