"""Built-in presets show their command line and take the user's own options."""

import shlex
from dataclasses import replace
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.application.encoder_test import run_encoder_test
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.encoding.extra_options import split_options
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.encoding import (
    AlacSettings,
    CommandSettings,
    FlacSettings,
    Mp3Settings,
    OpusSettings,
    OutputPreset,
    WaveSettings,
)
from openaudiocopy.encoding.native_commands import as_command_preset, command_preview
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.output_presets import preset_values, read_preset
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage

PRESETS = (
    OutputPreset(identifier="flac", name="FLAC", settings=FlacSettings(8)),
    OutputPreset(identifier="mp3", name="MP3", settings=Mp3Settings()),
    OutputPreset(identifier="alac", name="ALAC", settings=AlacSettings()),
    OutputPreset(identifier="opus", name="Opus", settings=OpusSettings()),
)


def test_options_are_split_like_a_shell_and_oac_keeps_its_own() -> None:
    assert split_options('-e  -p --lax -A "tukey(0.5)"') == (
        "-e",
        "-p",
        "--lax",
        "-A",
        "tukey(0.5)",
    )
    for codec_preset, option in zip(
        PRESETS, ("--output-name=x", "--tt", "--raw", "--bitrate=96"), strict=True
    ):
        with pytest.raises(ValueError, match="set by OpenAudioCopy"):
            replace(codec_preset, extra_options=option)
    with pytest.raises(ValueError, match="takes no additional"):
        OutputPreset(settings=WaveSettings(), write_tags=False, extra_options="-x")
    with pytest.raises(ValueError, match="takes no additional"):
        OutputPreset(settings=CommandSettings(), write_tags=False, extra_options="-x")


def test_options_are_saved_and_older_profiles_have_none() -> None:
    preset = replace(PRESETS[0], extra_options="-e -p")
    assert read_preset(preset_values(preset)) == preset
    older = preset_values(PRESETS[0])
    del older["extra_options"]
    assert read_preset(older).extra_options == ""


@pytest.mark.parametrize("preset", PRESETS, ids=lambda p: p.codec)
def test_the_command_line_shown_is_the_one_that_runs(preset: OutputPreset) -> None:
    arguments = command_preview(preset)
    assert arguments is not None
    assert "%source%" in arguments and any("%dest%" in a for a in arguments)
    if preset.codec == "flac":
        assert arguments[:3] == ("flac", "--silent", "--verify")
        assert "-8" in arguments
    with_options = command_preview(
        replace(preset, extra_options="--some-option" if preset.codec != "alac" else "")
    )
    assert with_options is not None


@pytest.mark.parametrize("preset", PRESETS, ids=lambda p: p.codec)
def test_a_copy_as_command_line_encoder_runs_on_a_wav_file(
    preset: OutputPreset,
) -> None:
    extra = {"flac": "-e", "mp3": "--lowpass 19", "alac": "", "opus": "--framesize 20"}
    copy = as_command_preset(replace(preset, extra_options=extra[preset.codec]))
    assert isinstance(copy.settings, CommandSettings)
    assert copy.identifier != preset.identifier and not copy.write_tags
    assert Path(copy.executable).is_absolute()
    # OAC's raw input options are left out: the copy reads a WAV file.
    assert "--raw" not in copy.settings.arguments
    assert "--force-raw-format" not in copy.settings.arguments
    if extra[preset.codec]:
        assert extra[preset.codec] in copy.settings.arguments

    test = run_encoder_test(copy, CancellationToken())
    assert test.exit_code == 0, test.output
    assert test.average_bitrate_kbps


@pytest.fixture
def window(qtbot: QtBot, tmp_path: Path) -> MainWindow:
    settings = Preferences(tmp_path / "current.cfg")
    settings.update({"drive/offset/accuraterip": False})
    window = MainWindow(settings=settings, library_path=tmp_path / "library.sqlite3")
    qtbot.addWidget(window)
    window.controller.load_virtual("quick")
    insertion = window.controller.insertion
    insertion.dismiss()
    qtbot.waitUntil(lambda: not insertion.runner.busy)
    window.model.check_all(False)
    window.model.check_rows([0], True)
    window.show()
    return window


def test_extraction_adds_the_users_options_and_still_checks_the_file(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    controller = window.controller
    preset = replace(PRESETS[0], extra_options="-e -p")
    controller.settings.update({}, outputs=(preset,))
    output = tmp_path / "rip"
    output.mkdir()
    dialog = controller.start_extraction(output, compressed=True)
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=60000)
    result = dialog.job_result
    assert result is not None
    assert result.phase == JobPhase.COMPLETED, result.failure
    encoded = [item for item in result.outputs if item.path.suffix == ".flac"]
    assert len(encoded) == 1 and encoded[0].validation is not None
    assert result.log_path is not None
    log = result.log_path.read_text(encoding="utf-16")
    assert "-8 --force-raw-format" in log and "-e -p" in log


def test_the_presets_page_shows_the_command_and_copies_it(
    qtbot: QtBot, tmp_path: Path
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.update({}, outputs=(PRESETS[0],))
    dialog = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(dialog)
    page = dialog.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page.presets.setCurrentRow(0)
    assert page.command_line.isVisibleTo(page)
    assert "-8" in shlex.split(page.command_line.toPlainText())

    page.codec_options.level.setValue(5)
    page.extra_options.setText("-e")
    shown = shlex.split(page.command_line.toPlainText())
    assert "-5" in shown and "-e" in shown
    page.extra_options.setText("--tag=X=1")
    assert "set by OpenAudioCopy" in page.command_line.toPlainText()
    page.extra_options.setText("-e")

    page.copy_command.click()
    presets = page.output_presets()
    assert len(presets) == 2
    copy = presets[1]
    assert isinstance(copy.settings, CommandSettings)
    assert copy.name == "FLAC (command line)"
    assert "-5 -e" in copy.settings.arguments
    assert presets[0].extra_options == "-e"
    assert not page.command_line.isVisibleTo(page)
