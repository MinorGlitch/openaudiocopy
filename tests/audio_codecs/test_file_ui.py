from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from support.codecs import ALAC, OPUS, decode
from support.indexed_disc import PCM
from support.splitting import fixture
from support.windows import make_window

from openaudiocopy.core.cue.model import SplitMode
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.ui.workflows import copy_range
from openaudiocopy.ui.workflows.copy_range import CopyRangeDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog
from openaudiocopy.ui.workflows.split_audio import SplitAudioDialog


@pytest.mark.parametrize("preset", [ALAC, OPUS], ids=["alac", "opus"])
def test_range_publishes_the_selected_filename(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preset: OutputPreset
) -> None:
    # The 12-sector test disc is shorter than EAC's minimum range.
    monkeypatch.setattr(copy_range, "MINIMUM_SECTORS", 0)
    window = make_window(qtbot, tmp_path)
    window.controller.settings.update({}, outputs=(preset,))
    chosen = tmp_path / ("selected" + preset.extension)
    calls = []

    def save(*args: object) -> tuple[str, str]:
        calls.append(args)
        return str(chosen), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save)
    try:
        window.controller.execute("range_compressed")
        selected = window.active_dialog
        assert isinstance(selected, CopyRangeDialog)
        selected.start_position.set_position(3)
        selected.end_position.set_position(3)
        selected.accept()
        qtbot.waitUntil(
            lambda: isinstance(window.active_dialog, EngineExtractionDialog)
        )
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog)
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
        assert dialog.job_result is not None
        assert dialog.job_result.phase == "Completed", dialog.job_result.failure
        assert str(calls[0][2]).endswith("Range" + preset.extension)
        assert chosen.is_file()
        actual = decode(chosen)
        assert len(actual) == 2352
        if preset.lossless:
            assert actual == PCM[3 * 2352 : 4 * 2352]
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_alac_split_preview_uses_m4a_extension(qtbot: QtBot, tmp_path: Path) -> None:
    cue = fixture(tmp_path, "noncompliant")
    window = make_window(qtbot, tmp_path)
    window.controller.settings.update({}, outputs=(ALAC,))
    dialog = SplitAudioDialog(
        cue,
        tmp_path,
        SplitMode.WITH_GAPS,
        window.controller.settings,
        window.controller.workspaces.current.encoders,
        window,
    )
    try:
        window.show_dialog(dialog)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        dialog.output.setCurrentIndex(1)
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        names = []
        for index in range(dialog.files.topLevelItemCount()):
            item = dialog.files.topLevelItem(index)
            assert item is not None
            names.append(item.text(0))
        assert names and all(name.endswith(".m4a") for name in names)
    finally:
        dialog.reject()
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
