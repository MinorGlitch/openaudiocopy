"""The existing trim checkbox controls actual audio rather than only persistence."""

from pathlib import Path

import pytest
from core.test_selected_extraction import read_wave
from core.test_silence_trimming import PCM, reference_trim, trim_drive
from encoding.helpers import decode
from PySide6.QtWidgets import QFileDialog
from pytestqt.qtbot import QtBot
from test_selected_extraction_ui import make_window

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


@pytest.mark.parametrize("compressed", [False, True])
def test_profile_trim_setting_reaches_extraction(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    window = make_window(qtbot, tmp_path)
    window.controller.load_drive(trim_drive())
    window.controller.settings.update({"extraction/trim_silence": True})
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path)
    )
    try:
        window.controller.execute("copy_compressed" if compressed else "copy_wav")
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog) and dialog.plan.effective_trim
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
        result = dialog.job_result
        assert result and result.phase == JobPhase.COMPLETED, result
        assert (
            decode(result.outputs[0].path)
            if compressed
            else read_wave(result.outputs[0].path)
        ) == reference_trim(PCM)[0]
        read = result.tracks[0].passes[0]
        assert (
            read.digest
            and window.controller.disc.tracks[0].copy_crc == read.digest.crc32
        )
        messages = [dialog.status.item(i).text() for i in range(dialog.status.count())]
        assert any("Source Copy CRC" in text for text in messages)
        assert any("Output Copy CRC" in text for text in messages)
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())
