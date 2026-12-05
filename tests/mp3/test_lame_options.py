"""EAC's LAME options on the MP3 preset: output mode, quality, maximum bitrate, CRC."""

import struct
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot
from support.encoding import pcm_input
from support.mp3 import decode

from openaudiocopy.audiofiles.mp3 import inspect_mp3
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import (
    AudioTags,
    BitrateMode,
    Mp3ChannelMode,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.encoding.mp3 import Mp3Adapter
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import load_profile
from openaudiocopy.preferences.output_presets import preset_values, read_preset
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage


def options(settings: Mp3Settings) -> tuple[str, ...]:
    return Mp3Adapter.encoding_options(OutputPreset(settings=settings))


def test_lames_defaults_leave_the_command_line_as_it_was() -> None:
    assert options(Mp3Settings()) == (
        "--resample",
        "44.1",
        "-m",
        "j",
        "--noreplaygain",
        "-V",
        "2",
    )


def test_eacs_lame_options_reach_the_command_line() -> None:
    chosen = options(
        Mp3Settings(
            channel_mode=Mp3ChannelMode.STEREO,
            quality=0,
            max_bitrate_kbps=256,
            crc=True,
        )
    )
    assert chosen[2:4] == ("-m", "s")
    for flag in (("-q", "0"), ("-p",), ("-B", "256")):
        position = chosen.index(flag[0])
        assert chosen[position : position + len(flag)] == flag

    # A constant bitrate has no maximum.
    constant = options(
        Mp3Settings(mode=BitrateMode.CBR, bitrate_kbps=128, max_bitrate_kbps=160)
    )
    assert "-B" not in constant
    # Force Mono mixes the CD's stereo down.
    assert options(Mp3Settings(channel_mode=Mp3ChannelMode.MONO))[2] == "-a"
    assert options(Mp3Settings(channel_mode=Mp3ChannelMode.DUAL))[2:4] == ("-m", "d")


def test_settings_the_controls_own_are_refused_as_typed_options() -> None:
    with pytest.raises(ValueError, match="below the average"):
        Mp3Settings(mode=BitrateMode.ABR, bitrate_kbps=192, max_bitrate_kbps=160)
    with pytest.raises(ValueError, match="quality"):
        Mp3Settings(quality=10)
    with pytest.raises(ValueError, match="maximum"):
        Mp3Settings(max_bitrate_kbps=300)
    for typed in ("-q 2", "-m s", "-a", "-p", "-h", "-f"):
        with pytest.raises(ValueError, match="set by OpenAudioCopy"):
            OutputPreset(settings=Mp3Settings(), extra_options=typed)


def test_presets_save_the_options_and_older_ones_use_lames_own() -> None:
    preset = OutputPreset(
        settings=Mp3Settings(
            channel_mode=Mp3ChannelMode.DUAL,
            quality=7,
            max_bitrate_kbps=224,
            crc=True,
        )
    )
    assert read_preset(preset_values(preset)) == preset

    older = preset_values(OutputPreset(settings=Mp3Settings()))
    for key in ("channel_mode", "quality", "max_bitrate_kbps", "crc"):
        del older[key]
    assert read_preset(older).settings == Mp3Settings()


@pytest.mark.parametrize(
    "settings",
    [
        Mp3Settings(channel_mode=Mp3ChannelMode.MONO, crc=True),
        Mp3Settings(
            mode=BitrateMode.CBR,
            bitrate_kbps=128,
            channel_mode=Mp3ChannelMode.MONO,
        ),
        Mp3Settings(channel_mode=Mp3ChannelMode.STEREO, quality=9, crc=True),
        Mp3Settings(
            mode=BitrateMode.ABR,
            bitrate_kbps=160,
            channel_mode=Mp3ChannelMode.DUAL,
            max_bitrate_kbps=192,
        ),
        Mp3Settings(vbr_quality=0, quality=0, max_bitrate_kbps=192),
    ],
    ids=["vbr-mono-crc", "cbr-mono", "stereo-fast-crc", "abr-dual", "vbr-capped"],
)
def test_each_choice_is_encoded_gapless_and_checked(
    tmp_path: Path, settings: Mp3Settings
) -> None:
    source = pcm_input(tmp_path)
    preset = OutputPreset(identifier="mp3", settings=settings, write_tags=False)
    adapter, token = Mp3Adapter(), CancellationToken()
    output = tmp_path / "out.mp3"
    validation = adapter.encode(
        source.path,
        output,
        source.digest,
        prepare_metadata(AudioTags(), preset),
        preset,
        adapter.resolve(preset, token),
        token,
        lambda *_: None,
    )
    assert validation.decoded.frames == source.digest.frames

    info = inspect_mp3(output)
    assert info.gapless and info.frames == source.digest.frames
    if settings.mode != BitrateMode.CBR:
        assert max(info.bitrates) <= settings.max_bitrate_kbps
    pcm = decode(output)
    assert len(pcm) == source.digest.frames * 4
    if settings.channel_mode == Mp3ChannelMode.MONO:
        # A mono MP3 decodes as two equal channels.
        samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
        assert samples[0::2] == samples[1::2]


def test_the_preset_editor_has_eacs_lame_options(qtbot: QtBot, tmp_path: Path) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    dialog = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(dialog)
    page = dialog.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page._add(codec="mp3")
    codec = page.codec_options
    assert codec.channel_mode.currentData() == Mp3ChannelMode.JOINT
    assert codec.lame_quality.currentText() == "3 (LAME default)"
    # OAC's MP3 preset always writes the header its check reads.
    assert codec.xing.isChecked() and not codec.xing.isEnabled()

    codec.mode.setCurrentIndex(codec.mode.findData(BitrateMode.CBR))
    assert not codec.max_bitrate.isEnabled()
    codec.mode.setCurrentIndex(codec.mode.findData(BitrateMode.VBR))
    assert codec.max_bitrate.isEnabled()

    codec.channel_mode.setCurrentIndex(codec.channel_mode.findData(Mp3ChannelMode.MONO))
    codec.lame_quality.setCurrentIndex(codec.lame_quality.findData(0))
    codec.max_bitrate.setCurrentIndex(codec.max_bitrate.findData(256))
    codec.mp3_crc.setChecked(True)
    command = page.command_line.toPlainText()
    assert " -a " in command and "-q 0" in command
    assert "-p" in command and "-B 256" in command

    dialog.accept()
    saved = load_profile(tmp_path / "current.cfg").outputs[-1]
    assert saved.settings == Mp3Settings(
        channel_mode=Mp3ChannelMode.MONO,
        quality=0,
        max_bitrate_kbps=256,
        crc=True,
    )
