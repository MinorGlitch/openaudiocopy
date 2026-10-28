"""Existing Normalize controls configure the ordinary extraction workflow."""

from pathlib import Path

import pytest
from core.test_normalization import reference_normalize
from core.test_selected_extraction import PCM, read_wave
from encoding.helpers import decode
from PySide6.QtWidgets import QFileDialog, QMessageBox, QSpinBox
from pytestqt.qtbot import QtBot
from test_selected_extraction_ui import make_window

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


@pytest.mark.parametrize("compressed", [False, True])
def test_saved_normalization_settings_apply_to_extraction(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    window = make_window(qtbot, tmp_path)
    window.controller.settings.update({"normalization/enabled": True})
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path)
    )
    try:
        window.controller.execute("copy_compressed" if compressed else "copy_wav")
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog)
        assert dialog.plan.normalization.enabled
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
        result = dialog.job_result
        assert result and result.phase == JobPhase.COMPLETED, result
        for item, shown in zip(
            result.tracks, window.controller.disc.tracks, strict=True
        ):
            peak = item.passes[-1].source_peak
            assert peak is not None
            tenths = peak * 1000 // 32767
            assert shown.peak == f"{tenths // 10}.{tenths % 10} %"
        for file, output in zip(dialog.plan.output.files, result.outputs, strict=True):
            raw = b"".join(
                PCM[s.source.start * 4 : s.source.end * 4] for s in file.spans
            )
            assert (
                decode(output.path) if compressed else read_wave(output.path)
            ) == reference_normalize(raw)
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_normalization_threshold_validation(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)
    controls = dialog.pages["Normalize"].controls
    lower = controls["lower_threshold"]
    upper = controls["upper_threshold"]
    assert isinstance(lower, QSpinBox) and isinstance(upper, QSpinBox)
    lower.setValue(100)
    upper.setValue(50)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: messages.append(args))
    dialog.accept()
    assert messages and settings.get("normalization/lower_threshold") == 85
    lower.setValue(30)
    dialog.accept()
    assert Preferences(settings.path).get("normalization/lower_threshold") == 30
