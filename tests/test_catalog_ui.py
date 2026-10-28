"""Catalog menu entries use the same progress workflow and accepted preferences."""

from pathlib import Path

import pytest
from core.test_catalog_extraction import reference_fade
from core.test_selected_extraction import PCM, read_wave
from encoding.helpers import decode
from PySide6.QtWidgets import QFileDialog, QMessageBox, QSpinBox
from pytestqt.qtbot import QtBot
from test_selected_extraction_ui import make_window

from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.output import OutputMode
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.workflows.engine_extraction import EngineExtractionDialog


@pytest.mark.parametrize("compressed", [False, True])
def test_catalog_menu_extracts_without_cue_or_changing_track_crcs(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    window = make_window(qtbot, tmp_path)
    window.controller.settings.update({"tools/create_cue": True})
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path)
    )
    try:
        for track in window.controller.disc.tracks:
            track.copy_crc = "12345678"
        window.controller.execute("catalog_compressed" if compressed else "catalog_wav")
        dialog = window.active_dialog
        assert isinstance(dialog, EngineExtractionDialog)
        assert dialog.plan.output_mode == OutputMode.CATALOG
        assert dialog.skip_button.isVisible()
        assert dialog.total_progress.isVisible()
        qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=15000)
        result = dialog.job_result
        assert result and result.phase == JobPhase.COMPLETED, result
        assert not result.cue_sheets
        for file, output in zip(dialog.plan.output.files, result.outputs, strict=True):
            expected = reference_fade(
                b"".join(
                    PCM[s.source.start * 4 : s.source.end * 4] for s in file.spans
                ),
                88200,
                88200,
            )
            assert (
                decode(output.path) if compressed else read_wave(output.path)
            ) == expected
        assert all(
            t.copy_crc == "12345678" and t.copy_status.startswith("Catalog:")
            for t in window.controller.disc.tracks
        )
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


def test_catalog_settings_validate_together_and_cancel_cleanly(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Preferences(tmp_path / "current.cfg")
    dialog = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(dialog)
    controls = dialog.pages["Catalog"].controls
    length = controls["length"]
    assert isinstance(length, QSpinBox)
    length.setValue(1)
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: messages.append(args))
    dialog.accept()
    assert messages and settings.get("catalog/length") == 15
    length.setValue(2)  # Each fade fits; overlapping fades are allowed.
    dialog.accept()
    assert Preferences(settings.path).get("catalog/length") == 2
    cancelled = SettingsDialog("eac", settings=settings)
    qtbot.addWidget(cancelled)
    control = cancelled.pages["Catalog"].controls["start"]
    assert isinstance(control, QSpinBox)
    control.setValue(120)
    cancelled.reject()
    assert settings.get("catalog/start") == 60
