import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot
from shiboken6 import isValid
from support.playback_ui import close, window_for

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.catalog import Scenario
from openaudiocopy.demo.writing import CONDITIONS
from openaudiocopy.devices.writing.offsets import WriterOffset
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.workflows.recorders import recording_context
from openaudiocopy.ui.workflows.virtual_disc import VirtualDiscDialog
from openaudiocopy.ui.writing.copy import CopyDiscWindow
from openaudiocopy.ui.writing.window import WritingWindow


@pytest.mark.parametrize("fail_write", [False, True])
def test_virtual_copy_uses_real_metadata_and_keeps_source_after_write(
    qtbot: QtBot, tmp_path: Path, fail_write: bool
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.execute("copy_disc")
        copier = window.document_windows[-1]
        assert isinstance(copier, CopyDiscWindow)
        assert not copier.isModal()
        qtbot.waitUntil(lambda: not copier.busy and copier.media is not None)
        copier.read.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)
        image = copier.image
        assert image is not None, copier.status.text()
        assert len(image.opened.project.tracks) == 6
        assert image.opened.project.title
        assert image.opened.project.catalog
        assert all(t.isrc for t in image.opened.project.tracks)
        assert copier.write.isEnabled()
        assert not copier.job_progress.isVisible()
        assert not copier.job_progress.result_prompt.isVisible()

        if fail_write:
            workspace = window.controller.virtual_workspace
            assert workspace is not None
            workspace.writer.insert(CONDITIONS[2], CancellationToken())
            copier.inspect()
            qtbot.waitUntil(lambda: not copier.busy)

        # A ready image is independent of whichever disc is loaded in the app.
        window.controller.audio_drive = None
        copier.write.click()
        assert copier.write_options.isVisible()
        assert copier.last_result is None
        copier.write_options.reject()
        assert copier.last_result is None
        copier.write.click()
        copier.write_options.write.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)
        assert copier.last_result is not None
        if fail_write:
            assert not copier.last_result.written
        else:
            assert copier.last_result.verification_status == "Matched", (
                copier.status.text()
            )
        assert not copier.job_progress.isVisible()
        assert copier.job_progress.result_prompt.isVisible()
        assert image.image.exists() and image.receipt.exists()
    finally:
        close(qtbot, window)


def test_saved_writer_offset_configures_both_writing_windows(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    controller = window.controller
    try:
        context = recording_context(controller)
        workspace = controller.virtual_workspace
        assert workspace is not None
        identity = context.identity(
            workspace.writer.recorder.identifier, CancellationToken()
        )
        context.offsets.save(WriterOffset(identity=identity, frames=113))
        for command, expected_type in (
            ("write_disc", WritingWindow),
            ("copy_disc", CopyDiscWindow),
        ):
            controller.execute(command)
            writer = window.document_windows[-1]
            assert isinstance(writer, expected_type)
            qtbot.waitUntil(
                lambda writer=writer: not writer.busy and writer.media is not None
            )
            assert writer.write_options.offsets.write == 113
            writer.reject()
            qtbot.waitUntil(lambda writer=writer: writer not in window.document_windows)
    finally:
        close(qtbot, window)


def test_a_copy_read_with_problems_is_written_only_after_asking(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    answers = ["Cancel", "Write anyway"]
    asked: list[str] = []

    def answer(box: QMessageBox) -> int:
        asked.append(box.informativeText())
        wanted = answers.pop(0)
        button = next(b for b in box.buttons() if b.text().endswith(wanted))
        button.click()
        return 0

    monkeypatch.setattr(QMessageBox, "exec", answer)
    try:
        window.controller.execute("copy_disc")
        copier = window.document_windows[-1]
        assert isinstance(copier, CopyDiscWindow)
        qtbot.waitUntil(lambda: not copier.busy and copier.media is not None)
        copier.read.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)
        clean = copier.image
        assert clean is not None and clean.read_problems == ()

        problems = ("Track 02: 3 suspicious positions, the first at 0:41",)
        copier.set_image(replace(clean, read_problems=problems))
        assert "read, with problems" in copier.copy_label.text()
        assert problems[0] in copier.copy_label.text()

        copier.write.click()
        assert problems[0] in asked[0]
        assert not copier.write_options.isVisible()

        copier.write.click()
        assert len(asked) == 2
        assert copier.write_options.isVisible()
        copier.write_options.reject()

        # Accepted once for this image.
        copier.write.click()
        assert len(asked) == 2
        assert copier.write_options.isVisible()
        copier.write_options.reject()
    finally:
        close(qtbot, window)


@pytest.mark.parametrize(("cd_text", "codes"), [(False, False), (True, False)])
def test_copy_window_starts_from_the_writer_preferences_for_text_and_codes(
    qtbot: QtBot, tmp_path: Path, cd_text: bool, codes: bool
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.settings.update(
            {
                "drive/writer/write_cd_text": cd_text,
                "drive/writer/write_codes": codes,
            }
        )
        for command in ("write_disc", "copy_disc"):
            window.controller.execute(command)
            writer = window.document_windows[-1]
            assert isinstance(writer, (WritingWindow, CopyDiscWindow))
            qtbot.waitUntil(lambda writer=writer: not writer.busy)
            assert writer.cdtext.isChecked() == cd_text
            assert writer.codes.isChecked() == codes
            writer.reject()
            qtbot.waitUntil(lambda writer=writer: writer not in window.document_windows)
    finally:
        close(qtbot, window)


def test_silence_for_unreachable_samples_is_a_notice_and_does_not_ask(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    asked: list[str] = []

    def answer(box: QMessageBox) -> int:
        asked.append(box.text())
        return 0

    monkeypatch.setattr(QMessageBox, "exec", answer)
    try:
        window.controller.load_virtual("quick", Scenario.LEAD_OUT_UNREADABLE)
        window.controller.execute("copy_disc")
        copier = window.document_windows[-1]
        assert isinstance(copier, CopyDiscWindow)
        qtbot.waitUntil(lambda: not copier.busy and copier.media is not None)
        copier.read.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)
        image = copier.image
        assert image is not None, copier.status.text()

        notice = (
            "The last 47 samples of the disc cannot be read at this drive's read "
            "offset. The copy has silence in their place."
        )
        assert image.read_problems == ()
        assert notice in copier.copy_label.text()
        assert (
            "The first 150 sectors of the disc could not be checked for hidden "
            "audio. The drive cannot read before sector 0."
        ) in copier.copy_label.text()
        assert "tracks ready to copy" in copier.copy_label.text()

        # What was read of the disc's text and codes is not one of the notices.
        assert "CD-Text: Read." not in copier.copy_label.text()
        assert copier.metadata_label.isVisible()
        assert "CD-Text: Read." in copier.metadata_label.text()

        copier.write.click()
        assert asked == []
        assert copier.write_options.isVisible()
        copier.write_options.write.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)
        result = copier.last_result
        assert result is not None
        assert result.verification_status == "Matched", copier.status.text()
    finally:
        close(qtbot, window)


def test_disc_starting_at_sector_zero_is_copied_from_the_virtual_drive(
    qtbot: QtBot, tmp_path: Path
) -> None:
    dialog = VirtualDiscDialog()
    qtbot.addWidget(dialog)
    index = dialog.album.findData("zero")
    assert index >= 0
    assert "first track at sector zero" in dialog.album.itemText(index)

    window, _ = window_for(qtbot, tmp_path)
    try:
        # This drive cannot read below sector zero at its read offset.
        window.controller.load_virtual("zero", Scenario.LEAD_IN_UNREADABLE)
        window.controller.execute("copy_disc")
        copier = window.document_windows[-1]
        assert isinstance(copier, CopyDiscWindow)
        qtbot.waitUntil(lambda: not copier.busy and copier.media is not None)
        copier.read.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)
        image = copier.image
        assert image is not None, copier.status.text()

        assert image.read_problems == ()
        assert not image.opened.project.prefix
        assert "the copy starts at sector zero" in copier.copy_label.text()
        assert "The first 47 samples of the disc" in copier.copy_label.text()

        copier.write.click()
        copier.write_options.write.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)
        result = copier.last_result
        assert result is not None and result.report is not None
        assert result.verification_status == "Matched", copier.status.text()
        report = json.loads(result.report.read_text())
        assert report["copy_source"]["warnings"] == list(image.warnings)
        assert report["copy_source"]["read_problems_accepted"] is False
    finally:
        close(qtbot, window)


def test_failed_source_read_names_the_reason_and_keeps_no_audio(
    qtbot: QtBot, tmp_path: Path
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        window.controller.load_virtual("quick", Scenario.UNREADABLE)
        window.controller.execute("copy_disc")
        copier = window.document_windows[-1]
        assert isinstance(copier, CopyDiscWindow)
        qtbot.waitUntil(lambda: not copier.busy and copier.media is not None)
        copier.read.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)

        assert copier.image is None
        assert not copier.write.isEnabled()
        assert not copier.metadata_label.isVisible()
        assert "Unreadable virtual sector" in copier.status.text()
        assert "The extraction log is in" in copier.status.text()
        (unfinished,) = copier.copy_service.root.iterdir()
        assert not tuple(unfinished.rglob("*.wav"))
        assert not tuple(unfinished.rglob(".oac-extraction*"))
    finally:
        close(qtbot, window)


def test_closed_copy_window_ignores_pending_source_handoff(
    qtbot: QtBot, tmp_path: Path
) -> None:
    main, _ = window_for(qtbot, tmp_path)
    pending: list[Callable[[], None]] = []
    try:
        main.controller.execute("copy_disc")
        copier = main.document_windows[-1]
        assert isinstance(copier, CopyDiscWindow)
        qtbot.waitUntil(lambda: not copier.busy and copier.media is not None)

        # Drive cleanup can finish after a separate document window was closed.
        copier.handoff = pending.append
        copier.read.click()
        assert len(pending) == 1
        copier.reject()
        qtbot.waitUntil(lambda: not isValid(copier))

        pending[0]()
        assert copier not in main.document_windows
    finally:
        close(qtbot, main)


def _read_copy(qtbot: QtBot, window: MainWindow) -> CopyDiscWindow:
    window.controller.execute("copy_disc")
    copier = window.document_windows[-1]
    assert isinstance(copier, CopyDiscWindow)
    qtbot.waitUntil(lambda: not copier.busy and copier.media is not None)
    copier.read.click()
    qtbot.waitUntil(lambda: not copier.busy, timeout=30000)
    assert copier.image is not None, copier.status.text()
    return copier


def test_copy_asks_before_writing_and_deletes_the_image_after(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    asked: list[str] = []

    def question(_parent: object, _title: str, text: str, *_args: object) -> object:
        asked.append(text)
        return answers.pop(0)

    monkeypatch.setattr(QMessageBox, "question", question)
    try:
        copier = _read_copy(qtbot, window)
        image = copier.image
        assert image is not None
        # EAC's two options sit under the image Write Options' fields.
        assert not copier.delete_image.isChecked()
        assert not copier.ask_before_writing.isChecked()
        copier.delete_image.setChecked(True)
        copier.ask_before_writing.setChecked(True)
        settings = window.controller.settings
        assert settings.get("write/copy_delete_image") is True
        assert settings.get("write/copy_ask_before_writing") is True

        # No leaves the options open and writes nothing.
        copier.write.click()
        copier.write_options.write.click()
        assert asked and "actually write data" in asked[0]
        assert copier.last_result is None and not copier.busy
        assert copier.write_options.isVisible()

        copier.write_options.write.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)
        result = copier.last_result
        assert result is not None and result.verification_status == "Matched"
        assert "The image file was deleted after writing." in result.notes
        assert not image.image.exists() and not image.receipt.exists()
        assert copier.image is None and not copier.write.isEnabled()
        assert "deleted after writing" in copier.copy_label.text()
        # The extraction report stays beside where the image was.
        assert any(image.receipt.parent.rglob("*.log"))
    finally:
        close(qtbot, window)


def test_a_test_write_of_a_copy_keeps_the_image_and_the_blank_disc(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: pytest.fail("a test write asks nothing")
    )
    try:
        copier = _read_copy(qtbot, window)
        image = copier.image
        assert image is not None
        copier.delete_image.setChecked(True)
        copier.ask_before_writing.setChecked(True)

        copier.write.click()
        options = copier.write_options
        assert options.form.isRowVisible(options.write_mode)
        options.write_mode.setCurrentIndex(options.write_mode.findData(True))
        options.write.click()
        assert copier.job_progress.windowTitle() == "CD Write Simulation"
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)

        result = copier.last_result
        assert result is not None and result.simulated and not result.written
        assert copier.image is image and image.receipt.exists()
        assert copier.media is not None and copier.media.blank
        assert copier.write.isEnabled()
    finally:
        close(qtbot, window)


def test_a_copy_that_does_not_read_back_keeps_its_image(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window, _ = window_for(qtbot, tmp_path)
    try:
        copier = _read_copy(qtbot, window)
        image = copier.image
        assert image is not None
        writer = copier.copy_service.writer
        write = writer.write

        def mismatched(*args: object, **kwargs: object) -> object:
            result = write(*args, **kwargs)  # type: ignore[arg-type]
            return replace(result, verification_status="Mismatched")

        monkeypatch.setattr(writer, "write", mismatched)
        copier.delete_image.setChecked(True)
        copier.write.click()
        copier.write_options.write.click()
        qtbot.waitUntil(lambda: not copier.busy, timeout=30000)

        result = copier.last_result
        assert result is not None and result.written
        assert "The image file was kept: read-back was mismatched." in result.notes
        assert copier.image is image and image.receipt.exists()
    finally:
        close(qtbot, window)
