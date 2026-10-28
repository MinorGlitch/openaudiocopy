"""Platform locations at the Qt boundary; persistence modules take explicit paths."""

from pathlib import Path

from PySide6.QtCore import QStandardPaths

from openaudiocopy.preferences import Preferences


def default_directory(key: str) -> Path:
    """Resolve portable empty preferences through the host's standard locations."""
    locations = QStandardPaths.StandardLocation
    location, suffix = {
        "directories/path": (locations.MusicLocation, ""),
        "editor/general/undo_path": (locations.AppLocalDataLocation, "editor/undo"),
        "editor/general/temporary_path": (locations.CacheLocation, "editor"),
        "metadata/local/path": (locations.AppLocalDataLocation, "freedb"),
    }[key]
    root = QStandardPaths.writableLocation(location)
    if not root:
        raise OSError(f"No platform directory is available for {key}")

    return Path(root) / suffix


def preference_directory(settings: Preferences, key: str) -> Path:
    value = settings.get(key)
    if not isinstance(value, str):
        raise TypeError(f"Expected a directory preference: {key}")

    path = Path(value).expanduser()
    # Foreign paths are relative on this host. Root paths are inherited EAC
    # defaults, not useful destinations. Keep custom paths even when offline.
    if not value.strip() or not path.is_absolute() or path.parent == path:
        return default_directory(key)

    return path


def default_preferences() -> Preferences:
    root = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppConfigLocation
    )
    if not root:
        raise OSError("No writable application configuration location")

    return Preferences(Path(root) / "current.cfg")


def library_directory() -> Path:
    root = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppLocalDataLocation
    )
    if not root:
        raise OSError("No writable application data location")

    return Path(root)
