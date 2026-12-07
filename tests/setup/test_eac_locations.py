"""Where the import pickers open: EAC's own folder, on Windows or under Wine."""

from pathlib import Path

from openaudiocopy.importing.eac.locations import (
    database_start,
    eac_folder,
    profile_start,
)


def test_windows_keeps_eac_data_in_roaming_appdata(tmp_path: Path) -> None:
    roaming = tmp_path / "Roaming"
    (roaming / "EAC" / "Profiles").mkdir(parents=True)
    (roaming / "EAC" / "CDDB.sdf").touch()

    folder = eac_folder({"APPDATA": str(roaming)})

    assert folder == roaming / "EAC"
    assert profile_start(folder) == str(roaming / "EAC" / "Profiles")
    assert database_start(folder) == str(roaming / "EAC" / "CDDB.sdf")


def test_wine_keeps_it_inside_the_prefix(tmp_path: Path) -> None:
    eac = tmp_path / ".wine/drive_c/users/listener/AppData/Roaming/EAC"
    eac.mkdir(parents=True)

    folder = eac_folder({"USER": "listener"}, home=tmp_path)

    assert folder == eac
    # Without a Profiles folder or a database the pickers open in EAC's folder.
    assert profile_start(folder) == str(eac)
    assert database_start(folder) == str(eac)


def test_without_eac_the_pickers_keep_their_default(tmp_path: Path) -> None:
    assert eac_folder({"APPDATA": str(tmp_path)}) is None
    assert eac_folder({"USER": "listener"}, home=tmp_path) is None
    assert profile_start(None) == ""
    assert database_start(None) == ""
