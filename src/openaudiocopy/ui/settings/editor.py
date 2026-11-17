"""Editor playback and working-folder preferences."""

from pathlib import Path
from shutil import disk_usage

from PySide6.QtWidgets import QLabel, QLineEdit

from openaudiocopy.preferences import Preferences

from .page import SettingsPage


def _space_indicator(path: QLineEdit, label: QLabel) -> None:
    def update() -> None:
        if not path.text().strip():
            label.setText("Not checked")
            return

        try:
            free = disk_usage(Path(path.text()).expanduser()).free
        except OSError:
            label.setText("Path unavailable")
        else:
            label.setText(f"{free / (1024 * 1024):,.0f} MB")

    path.textChanged.connect(update)
    update()


def editor(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "editor/general")
    page.check("follow_playback", "Follow display while playing audio", True)
    page.content.addSpacing(18)
    page.label(
        "Editing and undo use temporary disk space. Original files change only "
        "when you save. Save and reopen audio to release its edit history."
    )
    path = page.directory("temporary_path")
    browse = page.browse(path, directory=True)
    page.row("Working folder:", path, browse)
    free = QLabel()
    page.row("Free space:", free)
    _space_indicator(path, free)
    return page.finish()
