"""Only current native settings can be loaded, edited or imported."""

from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.importing.eac.profile_reader import WireField
from openaudiocopy.importing.eac.profiles import map_fields
from openaudiocopy.importing.profiles import read_profile
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.cfg import encode_profile, load_profile
from openaudiocopy.preferences.model import Profile, SettingsSnapshot
from openaudiocopy.ui.settings import SettingsDialog


@pytest.mark.parametrize("mode", ["fast", "paranoid"])
def test_eacs_fast_and_paranoid_modes_are_saved(mode: str) -> None:
    settings = Preferences()
    settings.update({"drive/extraction/mode": mode})
    assert settings.get("drive/extraction/mode") == mode


@pytest.mark.parametrize(
    "key,value",
    [
        ("general/alternate_playback", True),
        ("editor/compare/exact", True),
        ("drive/read/command", "d8"),
        ("drive/writer/offset", 30),
        ("drive/offset/speed", "actual"),
        ("write/cdrdao", "cdrdao"),
    ],
)
def test_settings_that_no_longer_exist_are_left_out_of_a_saved_profile(
    tmp_path: Path,
    key: str,
    value: bool | str | int,
) -> None:
    import json

    # Code cannot set a setting that does not exist.
    with pytest.raises(ValueError, match="Unknown preference"):
        SettingsSnapshot({key: value})

    path = tmp_path / "current.cfg"
    group, option = key.rsplit("/", 1)
    data = encode_profile(Profile("Current", SettingsSnapshot({"general/beep": True})))
    # Add a removed field to the relevant section of an otherwise current file,
    # as a file saved by an earlier version holds it.
    section = "[" + group.replace("/", ".") + "]"
    text = data.decode()
    entry = f"{option} = {json.dumps(value)}"
    if section in text:
        text = text.replace(section, section + "\n" + entry)
    else:
        text += f"\n{section}\n{entry}\n"
    path.write_text(text)
    unchanged = path.read_bytes()

    for read in (load_profile, read_profile):
        profile = read(path)
        assert key not in profile.settings.values
        # The settings that still exist are kept.
        assert profile.settings.get("general/beep") is True
    # Loading does not rewrite the file; the next save leaves the setting out.
    assert path.read_bytes() == unchanged
    assert encode_profile(load_profile(path)) == data


def test_an_old_preferences_file_does_not_stop_the_app(tmp_path: Path) -> None:
    path = tmp_path / "current.cfg"
    text = encode_profile(
        Profile("Current", SettingsSnapshot({"general/beep": True}))
    ).decode()
    path.write_text(text.replace("[write]", '[write]\ncdrdao = "cdrdao"', 1))

    settings = Preferences(path)

    assert settings.get("general/beep") is True
    settings.update({"general/beep": False})
    assert "cdrdao" not in path.read_text()


def test_eac_import_uses_current_encoder_and_provider_fields() -> None:
    incoming = map_fields(
        (
            WireField("NumEncodingThreads", (3).to_bytes(4, "little")),
            WireField("EMailUserName", "example\0".encode("utf-16-le"), True),
            WireField("EMailHostName", "example.invalid\0".encode("utf-16-le"), True),
            WireField("UseRawCDPlayMethod", (1).to_bytes(4, "little")),
        )
    )
    assert incoming.settings.get("encoding/workers") == 3
    assert incoming.settings.get("metadata/gnudb/email") == "example@example.invalid"
    assert "tools/compressor_threads" not in incoming.settings.values
    assert "general/alternate_playback" not in incoming.settings.values
    assert any(note.field == "UseRawCDPlayMethod" for note in incoming.notes)


def test_settings_offer_one_current_configuration_for_each_feature(
    qtbot: QtBot,
) -> None:
    settings = Preferences()
    compression = SettingsDialog("compression", settings=settings)
    database = SettingsDialog("database", settings=settings)
    editor = SettingsDialog("editor", settings=settings)
    general = SettingsDialog("eac", settings=settings)
    for dialog in (compression, database, editor, general):
        qtbot.addWidget(dialog)
    assert tuple(compression.pages) == ("Output Presets", "ID3 Tag", "Comment")
    assert tuple(database.pages) == (
        "Metadata Provider",
        "Proxy",
        "Export",
        "Lyrics",
    )
    assert tuple(editor.pages) == ("Editor",)
    assert "Additional Filename" not in general.pages
    pages = tuple(general.pages)
    assert pages[pages.index("Filename") + 1] == "Character Replacements"
    assert (
        not {"queue_compressors", "compressor_threads"}
        & general.pages["Tools"].controls.keys()
    )


@pytest.mark.parametrize(
    "category", ["eac", "drive", "compression", "database", "editor"]
)
def test_visible_setting_controls_have_working_consumers(
    qtbot: QtBot, category: str
) -> None:
    dialog = SettingsDialog(category, settings=Preferences())
    qtbot.addWidget(dialog)
    pending = [
        f"{page.prefix}/{name}"
        for page in dialog.pages.values()
        for name, control in page.controls.items()
        if control.property("unimplemented")
    ]
    assert pending == []
