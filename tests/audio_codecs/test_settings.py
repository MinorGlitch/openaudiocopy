from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.setup_service import make_setup

from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.encoding import AlacSettings, OpusMode, OpusSettings
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.ui.settings.outputs import OutputPresetsPage


@pytest.mark.parametrize("codec", ["alac", "opus"])
def test_codec_settings_and_executable_roundtrip(
    qtbot: QtBot, tmp_path: Path, codec: str
) -> None:
    preferences = Preferences(tmp_path / "profile.cfg")
    page = OutputPresetsPage(preferences)
    qtbot.addWidget(page)
    page._add(codec=codec)
    page.program.setText("/custom/" + ("refalac" if codec == "alac" else "opusenc"))
    if codec == "opus":
        options = page.codec_options
        options.opus_mode.setCurrentIndex(
            options.opus_mode.findData(OpusMode.CONSTRAINED)
        )
        options.opus_bitrate.setValue(192)
        options.complexity.setValue(7)
    page.replay_gain.setCurrentIndex(page.replay_gain.findData(GainMode.ALBUM))
    presets = page.output_presets()
    preferences.update({}, outputs=presets)
    actual = load_profile(tmp_path / "profile.cfg").outputs[-1]
    expected = (
        AlacSettings()
        if codec == "alac"
        else OpusSettings(mode=OpusMode.CONSTRAINED, bitrate_kbps=192, complexity=7)
    )
    assert actual.settings == expected
    assert actual.replay_gain == GainMode.ALBUM
    assert actual.executable == page.program.text()
    assert actual.extension == (".m4a" if codec == "alac" else ".opus")


@pytest.mark.parametrize("codec", ["alac", "opus"])
def test_setup_wizard_saves_new_codec(qtbot: QtBot, tmp_path: Path, codec: str) -> None:
    from openaudiocopy.ui.settings.wizard import ConfigurationWizard, SetupPage

    preferences = Preferences(tmp_path / "profile.cfg")
    wizard = ConfigurationWizard(service=make_setup(preferences))
    qtbot.addWidget(wizard)
    wizard.show()
    wizard.encoder._add(codec=codec)
    for _ in range(8):
        if wizard.currentId() == SetupPage.FINISH:
            break
        qtbot.waitUntil(lambda: not wizard.busy, timeout=10000)
        wizard.next()
    assert wizard.currentId() == SetupPage.FINISH
    qtbot.waitUntil(lambda: not wizard.busy, timeout=10000)
    wizard.accept()
    qtbot.waitUntil(lambda: not wizard.busy, timeout=10000)
    assert preferences.output_presets[-1].codec == codec
