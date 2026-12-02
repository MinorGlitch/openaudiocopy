"""Native presets survive import; malformed fields use ordinary validation errors."""

from pathlib import Path

import pytest

from openaudiocopy.core.models.encoding import FlacSettings, OutputPreset
from openaudiocopy.importing.profiles import commit_profile, read_profile
from openaudiocopy.preferences import Preferences, Profile, ProfileStore
from openaudiocopy.preferences.cfg import (
    decode_profile,
    encode_profile,
    load_profile,
    save_profile,
)


def test_native_import_preserves_complete_custom_disabled_preset(
    tmp_path: Path,
) -> None:
    preset = OutputPreset(
        identifier="archive",
        name="My archive",
        settings=FlacSettings(8),
        enabled=False,
        executable="/custom/flac",
        write_tags=False,
        embed_cover=False,
    )
    path = tmp_path / "source.cfg"
    save_profile(path, Profile("Source", outputs=(preset,)))
    incoming = read_profile(path)
    assert incoming.outputs == (preset,)
    preferences = Preferences()
    store = ProfileStore(tmp_path / "profiles", preferences)
    commit_profile(
        store,
        "Imported",
        preferences.snapshot,
        incoming,
        tuple(incoming.settings.values),
        (),
    )
    assert load_profile(tmp_path / "profiles/Imported.cfg").outputs == (preset,)


@pytest.mark.parametrize("field", ["name", "identifier", "executable"])
@pytest.mark.parametrize("value", ["null", "[]", "false", "123"])
def test_malformed_preset_text_raises_value_error(field: str, value: str) -> None:
    data = encode_profile(Profile("Source")).decode()
    original = {"name": '"FLAC"', "identifier": '"flac"', "executable": '""'}[field]
    data = data.replace(f"{field} = {original}", f"{field} = {value}")
    with pytest.raises(ValueError):
        decode_profile(data.encode())


def test_import_can_explicitly_keep_current_presets(tmp_path: Path) -> None:
    preferences = Preferences()
    preset = OutputPreset(identifier="current", settings=FlacSettings(0))
    preferences.update({}, outputs=(preset,))
    store = ProfileStore(tmp_path / "profiles", preferences)
    path = tmp_path / "source.cfg"
    save_profile(path, Profile("Source", outputs=()))
    incoming = read_profile(path)
    commit_profile(
        store, "Keep", preferences.snapshot, incoming, (), (), include_outputs=False
    )
    assert load_profile(tmp_path / "profiles/Keep.cfg").outputs == (preset,)


@pytest.mark.parametrize("folder", [None, "", "MP3/%albumartist%/%albumtitle%"])
def test_preset_folder_template_survives_native_storage(folder: str | None) -> None:
    preset = OutputPreset(identifier="copies", folder=folder)
    data = encode_profile(Profile("Source", outputs=(OutputPreset(), preset)))

    assert decode_profile(data).outputs[1].folder == folder


def test_preset_saved_without_a_folder_template_writes_in_the_album_folder() -> None:
    data = encode_profile(Profile("Source")).decode()
    assert "folder = null\n" in data
    data = data.replace("folder = null\n", "")

    assert decode_profile(data.encode()).outputs[0].folder is None


@pytest.mark.parametrize("value", ["[]", "false", "123"])
def test_malformed_preset_folder_raises_value_error(value: str) -> None:
    data = encode_profile(Profile("Source")).decode()
    data = data.replace("folder = null", f"folder = {value}")
    with pytest.raises(ValueError):
        decode_profile(data.encode())
