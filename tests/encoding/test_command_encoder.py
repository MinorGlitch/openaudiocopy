"""A user's own command-line encoder, like EAC's External Compression."""

from collections import Counter
from pathlib import Path

import pytest
from openaudiocopy_flac import executable
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from openaudiocopy.core.encoding.command_line import (
    CommandValues,
    check_template,
    convert_legacy,
    expand,
)
from openaudiocopy.core.encoding.command_templates import TEMPLATES, template_for
from openaudiocopy.core.jobs.model import JobPhase, JobResult
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.models.encoding import CommandSettings, OutputPreset
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.importing.eac.profile_reader import WireField
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.output_presets import preset_values, read_preset
from openaudiocopy.ui.main_window import MainWindow
from openaudiocopy.ui.settings import SettingsDialog
from openaudiocopy.ui.settings.encoder_test import EncoderTestDialog
from openaudiocopy.ui.settings.outputs import OutputPresetsPage

VALUES = CommandValues(
    source="/work/in.wav",
    destination="/work/out.mp3",
    original="/music/01 - Song.mp3",
    fields={"title": 'Say "Hi" now', "tracknr2": "01", "comment": ""},
    high_quality=False,
    cover=True,
)


def flac_preset(arguments: str | None = None, **switches: bool) -> OutputPreset:
    template = template_for("flac")
    return OutputPreset(
        identifier="command-flac",
        name="My FLAC",
        executable=str(executable()),
        write_tags=False,
        embed_cover=False,
        settings=CommandSettings(
            scheme="flac",
            extension="flac",
            arguments=arguments or template.arguments,
            **switches,
        ),
    )


def test_values_stay_one_argument_and_conditions_follow_eac() -> None:
    arguments = expand(
        '-V 2 %ishigh%-q 0%ishigh%%islow%-q 7%islow% --tt "%title%" '
        '--tn %TRACKNR% %comment% "%comment%" '
        '%hascover%--ti "%coverfile%"%hascover% %crcenabled%-p%crcenabled% '
        "100%% %source% %dest%",
        VALUES,
    )
    assert arguments == (
        "-V",
        "2",
        "-q",
        "7",
        "--tt",
        'Say "Hi" now',
        "--tn",
        "01",
        "",
        "--ti",
        "",
        "100%",
        "/work/in.wav",
        "/work/out.mp3",
    )
    # Several open sections: text is kept when any of them holds.
    assert expand("%ishigh%%hascover%A%hascover%%ishigh% %dest%", VALUES) == (
        "A",
        "/work/out.mp3",
    )


@pytest.mark.parametrize(
    ("template", "problem"),
    [
        ("%bogus% %dest%", "Invalid replacement tag found: %bogus%"),
        ("50% %dest%", "needs a closing %"),
        ("%ishigh%-q 0 %dest%", "Close each condition"),
    ],
)
def test_templates_eac_refuses(template: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        check_template(template)


def test_older_placeholders_are_rewritten_as_eac_does() -> None:
    assert convert_legacy('%s %d --tt "%t" 5%%') == '%source% %dest% --tt "%title%" 5%%'
    # A command that already uses the current placeholders is kept.
    assert convert_legacy("%source% %d") == "%source% %d"


def test_every_template_is_a_valid_command_line() -> None:
    for template in TEMPLATES:
        check_template(template.arguments)
        if template.extension:
            CommandSettings(
                scheme=template.key,
                extension=template.extension,
                arguments=template.arguments,
            )


def test_settings_need_dest_an_extension_and_no_replaygain() -> None:
    with pytest.raises(ValueError, match="%dest%"):
        CommandSettings(arguments="%source%")
    with pytest.raises(ValueError, match="extension"):
        CommandSettings(extension=".mp3")
    with pytest.raises(ValueError, match="ReplayGain"):
        OutputPreset(
            settings=CommandSettings(), write_tags=False, replay_gain=GainMode.TRACK
        )
    # EAC's "Add ID3 tag" is for MP3 files only.
    OutputPreset(settings=CommandSettings(extension="mp3"), write_tags=True)
    with pytest.raises(ValueError, match="only for MP3"):
        OutputPreset(settings=CommandSettings(extension="wv"), write_tags=True)


def test_command_presets_are_saved_in_profiles() -> None:
    preset = flac_preset(crc=True, high_quality=False, check_exit_code=False)
    assert read_preset(preset_values(preset)) == preset
    assert preset.extension == ".flac" and preset.lossless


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


def extract(
    qtbot: QtBot, window: MainWindow, preset: OutputPreset, output: Path
) -> JobResult:
    controller = window.controller
    controller.settings.update({}, outputs=(preset,))
    output.mkdir()
    dialog = controller.start_extraction(output, compressed=True)
    qtbot.waitUntil(lambda: dialog.job_result is not None, timeout=60000)
    result = dialog.job_result
    assert result is not None
    return result


def test_extraction_runs_the_users_encoder_with_eac_placeholders(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    result = extract(qtbot, window, flac_preset(), tmp_path / "rip")
    assert result.phase == JobPhase.COMPLETED, result.failure

    track = window.controller.disc.tracks[0]
    encoded = [item for item in result.outputs if item.path.suffix == ".flac"]
    assert [item.path.name for item in encoded] == [
        f"{track.number:02d} - {track.title}.flac"
    ]
    # OAC did not tag the file: everything in it came through the command line.
    tags = Counter(read_metadata(encoded[0].path).tags)
    assert tags["TITLE", track.title] == 1
    assert tags["TRACKNUMBER", f"{track.number:02d}"] == 1
    assert encoded[0].validation is None
    # No temporary WAV file is left beside the output.
    assert not list(tmp_path.rglob("*.encoder-input.wav"))

    assert result.log_path is not None
    log = result.log_path.read_text(encoding="utf-16")
    assert "User Defined Encoder" in log
    assert '-T "TITLE=%title%"' in log
    assert "only its exit code was checked" in log


def test_a_failing_encoder_names_its_command_line(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    result = extract(
        qtbot,
        window,
        flac_preset("--no-such-option -o %dest% %source%"),
        tmp_path / "a",
    )
    assert result.output_errors or result.encodings
    errors = " ".join(item.message for item in result.output_errors) + " ".join(
        outcome.error for outcome in result.encodings
    )
    assert "exited with code" in errors and "Command line:" in errors


def test_without_the_exit_code_check_a_missing_file_still_fails(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    result = extract(
        qtbot,
        window,
        flac_preset("--no-such-option -o %dest% %source%", check_exit_code=False),
        tmp_path / "b",
    )
    errors = " ".join(item.message for item in result.output_errors) + " ".join(
        outcome.error for outcome in result.encodings
    )
    assert "wrote no file at %dest%" in errors


def test_test_encoder_shows_the_command_and_can_take_the_bitrate(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    preferences.update({}, outputs=(flac_preset(),))
    dialog = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(dialog)
    page = dialog.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page.presets.setCurrentRow(0)
    assert page.test_encoder.isVisibleTo(page)
    assert not page.tags.isEnabled() and not page.replay_gain.isEnabled()

    opened: list[EncoderTestDialog] = []

    def exec_(self: EncoderTestDialog) -> int:
        opened.append(self)
        qtbot.waitUntil(lambda: self.result_value is not None, timeout=30000)
        self.take_bitrate.setChecked(True)
        return 1

    monkeypatch.setattr(EncoderTestDialog, "exec", exec_)
    page.test_encoder.click()
    test = opened[0].result_value
    assert test is not None and test.exit_code == 0
    assert "TITLE=Dancing Queen" in test.command_line
    assert test.average_bitrate_kbps is not None
    assert page.codec_options.command_bitrate.value() == test.average_bitrate_kbps
    assert opened[0].exit_code.text().startswith("0")


def test_choosing_a_scheme_fills_the_command_and_asks_before_replacing_edits(
    qtbot: QtBot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preferences = Preferences(tmp_path / "current.cfg")
    dialog = SettingsDialog("compression", settings=preferences)
    qtbot.addWidget(dialog)
    page = dialog.pages["Output Presets"]
    assert isinstance(page, OutputPresetsPage)
    page._add(codec="command")
    options = page.codec_options
    assert options.arguments.text() == "%source% %dest%"

    options.scheme.setCurrentIndex(options.scheme.findData("wavpack"))
    options._scheme_chosen()
    assert options.extension.text() == "wv"
    assert options.arguments.text() == template_for("wavpack").arguments

    options.arguments.setText("-x %source% %dest%")
    answers = [QMessageBox.StandardButton.No]
    monkeypatch.setattr(QMessageBox, "question", lambda *_: answers.pop())
    options.scheme.setCurrentIndex(options.scheme.findData("lame"))
    options._scheme_chosen()
    assert options.arguments.text() == "-x %source% %dest%"

    page.program.setText(str(executable()))
    preset = page.output_presets()[-1]
    assert isinstance(preset.settings, CommandSettings)
    assert preset.settings.scheme == "lame" and not preset.write_tags


def _number(name: str, value: int) -> WireField:
    return WireField(name, value.to_bytes(4, "little"))


def _text(name: str, value: str) -> WireField:
    return WireField(name, (value + "\0").encode("utf-16-le"), True)


def test_eac_user_defined_encoders_are_imported_with_their_command_line() -> None:
    from openaudiocopy.importing.eac.profiles import map_fields

    result = map_fields(
        (
            _number("ExternalEncoderType", 20),
            _text("ExternalEncoderExtension", ".wv"),
            _text("ExternalEncoderProgram", "C:\\Tools\\wavpack.exe"),
            _text("ExternalEncoderOptions", "-hh %s %d"),
            _number("ExternalEncodeRate", 320),
            _number("ExternalEncoderHQ", 0),
            _number("ExternalEncoderCheckReturnCode", 1),
            _number("UseExternalEncoder", 1),
        )
    )
    assert result.outputs is not None
    (preset,) = result.outputs
    assert isinstance(preset.settings, CommandSettings)
    assert preset.settings.arguments == "-hh %source% %dest%"
    assert preset.extension == ".wv"
    assert preset.settings.bitrate_kbps == 320
    assert not preset.settings.high_quality and preset.settings.check_exit_code
    assert preset.executable == "C:\\Tools\\wavpack.exe" and not preset.write_tags


@pytest.mark.parametrize("lyrics", ["Line one\nLíne two", ""])
def test_lyrics_reach_the_command_line_and_a_text_file(
    tmp_path: Path, lyrics: str
) -> None:
    import sys

    from support.encoding import pcm_input

    from openaudiocopy.core.control import CancellationToken
    from openaudiocopy.encoding.command import LYRICS_NAME, encode, resolve
    from openaudiocopy.encoding.input import EncoderMetadata

    # The "encoder" copies the lyrics file, or writes "none", to %dest%.
    script = (
        "import shutil, sys; "
        "shutil.copy(sys.argv[1], sys.argv[2]) if len(sys.argv) > 2 "
        "else open(sys.argv[1], 'w').write('none')"
    )
    preset = OutputPreset(
        executable=sys.executable,
        write_tags=False,
        settings=CommandSettings(
            extension="txt",
            arguments=f'-c "{script}" %haslyrics%%lyricsfile%%haslyrics% %dest%',
        ),
    )
    source = pcm_input(tmp_path / "source")
    destination = tmp_path / "out" / "track.txt"
    destination.parent.mkdir()
    cancel = CancellationToken()
    tags = EncoderMetadata(command_fields=(("lyrics", lyrics),) if lyrics else ())

    encode(
        source.path,
        destination,
        source.digest,
        tags,
        preset,
        resolve(preset, cancel),
        cancel,
        lambda *_: None,
    )
    assert destination.read_text(encoding="utf-8") == (lyrics or "none")
    assert not (destination.parent / LYRICS_NAME).exists()
