from pathlib import Path

import pytest
from playback.test_ui import close, window_for
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.writing import CONDITIONS
from openaudiocopy.devices.writing.offsets import WriterOffset
from openaudiocopy.ui.workflows.recorders import recording_context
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
            assert writer.write_offset.value() == 113
            writer.reject()
            qtbot.waitUntil(lambda writer=writer: writer not in window.document_windows)
    finally:
        close(qtbot, window)
