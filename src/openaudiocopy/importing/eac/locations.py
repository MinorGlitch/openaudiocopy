"""Where Exact Audio Copy keeps the profiles and CD database OAC can import.

EAC saves both in its folder in the user's roaming application data:
profiles in its Profiles folder and the CD database as CDDB.sdf. Under
Wine that folder is inside the Wine prefix.
"""

import getpass
import os
from collections.abc import Mapping
from pathlib import Path

PROFILES = "Profiles"
DATABASE = "CDDB.sdf"


def eac_folder(
    environment: Mapping[str, str] = os.environ,
    home: Path | None = None,
) -> Path | None:
    """EAC's own data folder on this computer, if there is one."""
    candidates = []
    if "APPDATA" in environment:
        candidates.append(Path(environment["APPDATA"]) / "EAC")
    else:
        home = home or Path.home()
        prefix = Path(environment.get("WINEPREFIX", home / ".wine"))
        user = environment.get("USER") or getpass.getuser()
        candidates.append(prefix / "drive_c/users" / user / "AppData/Roaming/EAC")

    for folder in candidates:
        if folder.is_dir():
            return folder
    return None


def profile_start(folder: Path | None) -> str:
    """Where the profile picker opens: EAC's Profiles folder when it exists.
    An empty string leaves the picker at its default."""
    if folder is None:
        return ""
    if (folder / PROFILES).is_dir():
        return str(folder / PROFILES)
    return str(folder)


def database_start(folder: Path | None) -> str:
    """Where the database picker opens, with CDDB.sdf chosen when it exists."""
    if folder is None:
        return ""
    if (folder / DATABASE).is_file():
        return str(folder / DATABASE)
    return str(folder)
