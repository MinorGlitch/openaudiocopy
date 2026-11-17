"""The four menu commands split actual files without a loaded optical drive."""

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot
from splitting.test_metadata_policy import tagged_sources
from splitting.test_repeated_metadata import values
from splitting.test_split import fixture
from test_selected_extraction_ui import make_window

from openaudiocopy.application.splitting.model import MetadataPreference
from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.ui.workflows.split_audio import SplitAudioDialog


@pytest.mark.parametrize(
    ("command", "mode"),
    [
        ("split_with_gaps", SplitMode.WITH_GAPS),
        ("split_corrected", SplitMode.CORRECTED),
        ("split_without_gaps", SplitMode.WITHOUT_GAPS),
        ("split_indices", SplitMode.INDICES),
    ],
)
def test_split_menu_uses_file_job(
    qtbot: QtBot,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    mode: SplitMode,
) -> None:
    cue = fixture(tmp_path, "noncompliant")
    window = make_window(qtbot, tmp_path)
    window.controller.clear_disc()
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.split_audio.QFileDialog.getOpenFileName",
        lambda *_: (str(cue), ""),
    )
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.split_audio.QFileDialog.getExistingDirectory",
        lambda *_: str(tmp_path),
    )
    try:
        window.controller.execute(command)
        assert window.active_dialog is None
        dialog = window.document_windows[-1]
        assert isinstance(dialog, SplitAudioDialog)
        assert dialog.windowModality() == Qt.WindowModality.NonModal
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        assert dialog.mode == mode and dialog.start_button.isEnabled()
        dialog.start_button.click()
        qtbot.waitUntil(
            lambda: not dialog.busy and dialog.split_result is not None, timeout=10000
        )
        assert dialog.split_result and dialog.split_result.status == "Completed"
        assert dialog.split_result.outputs
        assert window.controller.audio_drive is None
        assert not window.controller.engine.busy
        dialog.accept()
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_metadata_choice_rebuilds_preview_and_controls_the_job(
    qtbot: QtBot, tmp_path: Path
) -> None:
    cue = tagged_sources(tmp_path)
    window = make_window(qtbot, tmp_path)
    dialog = SplitAudioDialog(
        cue,
        tmp_path,
        SplitMode.CORRECTED,
        window.controller.settings,
        window.controller.workspaces.current.encoders,
        window,
    )
    try:
        window.show_dialog(dialog)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        assert not dialog.cue_metadata.isChecked()
        assert "cannot preserve" in dialog.status.text()
        assert "album artist" in dialog.status.text()
        assert dialog.plan is not None
        assert dialog.plan.document.tracks[0].title == "Embedded title 1"

        dialog.output.setCurrentIndex(1)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        assert "cannot preserve" not in dialog.status.text()
        for selected, title in ((True, "CUE title 1"), (False, "Embedded title 1")):
            previous = dialog.plan
            dialog.cue_metadata.setChecked(selected)
            qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
            assert dialog.plan is not previous
            assert dialog.plan is not None
            assert dialog.plan.document.tracks[0].title == title
            first_item = dialog.files.topLevelItem(0)
            assert first_item is not None
            assert title in first_item.text(0)
            preference = (
                MetadataPreference.CUE if selected else MetadataPreference.EMBEDDED
            )
            assert dialog.plan.options.metadata_preference == preference

        dialog.cue_metadata.setChecked(True)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        dialog.start_button.click()
        assert not dialog.cue_metadata.isEnabled()
        qtbot.waitUntil(
            lambda: not dialog.busy and dialog.split_result is not None, timeout=10000
        )
        assert dialog.split_result is not None
        assert dialog.split_result.status == "Completed", dialog.split_result.error
        tags = read_metadata(dialog.split_result.outputs[0].path).tags
        assert values(tags, "ARTIST") == ("CUE artist",)
        assert values(tags, "ALBUMARTIST") == ("CUE album artist",)
        dialog.accept()
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
