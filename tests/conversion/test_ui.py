"""Both menu actions use actual file conversion, including without a drive."""

import threading
from pathlib import Path

import pytest
from encoding.helpers import pcm
from PySide6.QtCore import Qt
from pytestqt.qtbot import QtBot
from splitting.test_split import read_audio, write_audio
from test_selected_extraction_ui import make_window

from openaudiocopy.application.conversion.model import WAVE_OUTPUT
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.preferences import Preferences, Profile
from openaudiocopy.preferences.cfg import decode_profile, encode_profile
from openaudiocopy.ui.settings.outputs import OutputPresetsPage
from openaudiocopy.ui.workflows.convert_audio import ConvertAudioDialog


@pytest.mark.parametrize("command", ["compress_wavs", "decompress"])
def test_commands_convert_without_drive(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    suffix = ".flac" if command == "decompress" else ".wav"
    source = tmp_path / ("input" + suffix)
    write_audio(source, pcm())
    original = source.read_bytes()
    window = make_window(qtbot, tmp_path)
    window.controller.clear_disc()
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.convert_audio.QFileDialog.getOpenFileNames",
        lambda *_: ([str(source)], ""),
    )
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.convert_audio.QFileDialog.getExistingDirectory",
        lambda *_: str(tmp_path),
    )
    try:
        window.controller.execute(command)
        assert window.active_dialog is None
        dialog = window.document_windows[-1]
        assert isinstance(dialog, ConvertAudioDialog)
        assert dialog.windowModality() == Qt.WindowModality.NonModal
        qtbot.waitUntil(lambda: not dialog.busy and dialog.plan is not None)
        assert dialog.start_button.isEnabled()
        assert dialog.plan is not None
        assert not dialog.plan.directory.exists()
        assert dialog.queue is window.controller.workspaces.current.encoders
        dialog.start_button.click()
        qtbot.waitUntil(
            lambda: not dialog.busy and dialog.conversion_result is not None,
            timeout=10000,
        )
        result = dialog.conversion_result
        assert result is not None and result.status == "Completed", dialog.status.text()
        assert len(result.tasks) == 1
        assert read_audio(result.tasks[0].request.destination) == pcm()
        assert source.read_bytes() == original
        assert window.controller.audio_drive is None
        dialog.accept()
    finally:
        window.close()
        qtbot.waitUntil(lambda: not window.isVisible())


@pytest.mark.parametrize("when", ["file-picker", "folder-picker"])
def test_closing_during_selection_does_not_open_conversion(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    window = make_window(qtbot, tmp_path)
    folders = []

    def files(*_args: object) -> tuple[list[str], str]:
        if when == "file-picker":
            window.close()
        return [str(tmp_path / "input.wav")], ""

    def folder(*_args: object) -> str:
        folders.append(True)
        window.close()
        return str(tmp_path)

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.convert_audio.QFileDialog.getOpenFileNames", files
    )
    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.convert_audio.QFileDialog.getExistingDirectory",
        folder,
    )
    window.controller.execute("compress_wavs")
    qtbot.waitUntil(lambda: not window.isVisible())
    assert window.active_dialog is None
    assert not window.document_windows
    assert len(folders) == (0 if when == "file-picker" else 1)


def test_close_cancels_preview_and_waits_for_worker(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, finished = threading.Event(), threading.Event()

    def waiting(
        _paths: object,
        _destination: object,
        _options: object,
        cancel: CancellationToken,
        _progress: object,
    ) -> None:
        entered.set()
        try:
            while True:
                cancel.wait(0.01)
        finally:
            finished.set()

    monkeypatch.setattr(
        "openaudiocopy.ui.workflows.convert_audio.prepare_conversion", waiting
    )
    window = make_window(qtbot, tmp_path)
    dialog = ConvertAudioDialog(
        (tmp_path / "input.wav",),
        tmp_path,
        window.controller.settings,
        window.controller.workspaces.current.encoders,
        window,
    )
    window.show_document_window(dialog)
    qtbot.waitUntil(entered.is_set)
    window.close()
    qtbot.waitUntil(lambda: not window.isVisible())
    assert finished.is_set()
    assert not dialog.busy


def test_wav_preset_profile_and_editor_do_not_offer_encoder_settings(
    qtbot: QtBot,
) -> None:
    profile = Profile("WAV", outputs=(WAVE_OUTPUT,))
    assert decode_profile(encode_profile(profile)).outputs == (WAVE_OUTPUT,)
    settings = Preferences()
    settings.update({}, outputs=(WAVE_OUTPUT,))
    page = OutputPresetsPage(settings)
    qtbot.addWidget(page)
    assert "WAV" in page.codec.text()
    assert not page.program.isEnabled() and not page.browse_button.isEnabled()
    assert not page.tags.isEnabled() and not page.cover.isEnabled()
    assert not page.replay_gain.isEnabled()
    assert page.output_presets() == (WAVE_OUTPUT,)
