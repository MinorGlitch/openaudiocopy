"""WAV editor options without audio processing."""

from pathlib import Path
from shutil import disk_usage

from PySide6.QtWidgets import QLabel, QLineEdit

from openaudiocopy.preferences import Preferences

from .page import SettingsPage, enabled_by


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
    page.check("waveform_profile", "Create waveform profile on hard disk", True)
    page.check("double_mono", "Double channels on mono playback")
    page.content.addSpacing(18)

    undo = page.check("undo_enabled", "Use Undo", True)
    undo_path = page.directory("undo_path")
    undo_browse = page.browse(undo_path, directory=True)
    page.row("Undo path:", undo_path, undo_browse, indent=24)

    undo_space = QLabel()
    page.row("Space left on Undo drive:", undo_space, indent=24)
    _space_indicator(undo_path, undo_space)
    enabled_by(undo, undo_path, undo_browse)

    page.content.addSpacing(18)

    group, selected = page.radio_group("temporary_storage", 0)
    page.radio(
        group, "memory", "Use main memory for storing temporary data", 0, selected
    )
    disk = page.radio(group, "disk", "Use temporary file on a hard disk", 1, selected)
    temp_path = page.directory("temporary_path")
    temp_browse = page.browse(temp_path, directory=True)
    page.row("Temp path:", temp_path, temp_browse, indent=24)

    temp_space = QLabel()
    page.row("Space left on Temp drive:", temp_space, indent=24)
    _space_indicator(temp_path, temp_space)
    enabled_by(disk, temp_path, temp_browse)

    return page.finish()


def compare(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "editor/compare")
    page.check("exact", "Determine differences more exactly")
    page.label(
        "This option makes comparison of two WAV files more exact. On the other hand, "
        "it slows down comparison, making the calculation extremely slow for files "
        "with many differences (e.g. two completely different files).",
        indent=24,
    )

    return page.finish()


def record(settings: Preferences) -> SettingsPage:
    page = SettingsPage(settings, "editor/record")
    page.check("disable_meter", "Do not use dB level meter on recording")
    page.check("free_memory", "Try to free memory before loop recording")

    return page.finish()
