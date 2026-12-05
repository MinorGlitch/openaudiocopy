"""EAC-style property dialogs with staged, portable UI preferences."""

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QMessageBox,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.shortcuts import check_shortcuts
from openaudiocopy.external.lrclib.search import server_address
from openaudiocopy.library.export_lines import validate_export_line
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.catalog import catalog_settings
from openaudiocopy.preferences.id3 import check_cover_name
from openaudiocopy.preferences.model import SettingsSource
from openaudiocopy.preferences.naming import check_naming
from openaudiocopy.preferences.network import proxy_server
from openaudiocopy.preferences.normalization import normalization_settings
from openaudiocopy.ui.shortcuts import shortcut_bindings
from openaudiocopy.ui.storage import default_preferences
from openaudiocopy.ui.theme import apply_preferences

from . import database, drive, eac, editor, shortcuts, tags
from .drive_sheet import DrivePages, DriveSheet
from .outputs import OutputPresetsPage
from .page import SettingsPage, SettingValue
from .shortcuts import command_labels
from .tabs import PropertyTabs

type SettingsCategory = Literal["eac", "drive", "compression", "database", "editor"]
type PageFactory = Callable[[Preferences], SettingsPage]
type DrivePageFactory = Callable[[SettingsSource], SettingsPage]

# Drive Options pages read a drive's own values over the general ones.
DRIVE_PAGES: tuple[tuple[str, DrivePageFactory], ...] = (
    ("Extraction Method", drive.extraction_method),
    ("Drive", drive.drive),
    ("Offset / Speed", drive.offset),
    ("Gap Detection", drive.gaps),
    ("Writer", drive.writer),
)

PAGE_FACTORIES: dict[SettingsCategory, tuple[tuple[str, PageFactory], ...]] = {
    "editor": (("Editor", editor.editor),),
    "eac": (
        ("Extraction", eac.extraction),
        ("General", eac.general),
        ("Tools", eac.tools),
        ("Normalize", eac.normalize),
        ("Filename", eac.filename),
        ("Character Replacements", eac.replacements),
        ("Catalog", eac.catalog),
        ("Directories", eac.directories),
        ("Write", eac.write),
        ("Audio Plugins", eac.audio_plugins),
        ("Shortcuts", shortcuts.shortcuts),
    ),
    "drive": DRIVE_PAGES,
    "compression": (
        ("Output Presets", OutputPresetsPage),
        ("ID3 Tag", tags.id3_tag),
        ("Comment", tags.comment),
    ),
    "database": (
        ("Metadata Provider", database.provider),
        ("Proxy", database.proxy),
        ("Export", database.export),
        ("Lyrics", database.lyrics),
    ),
}

TITLES: dict[SettingsCategory, str] = {
    "eac": "OAC Options",
    "drive": "Drive Options",
    "compression": "Compression Options",
    "database": "Database Options",
    "editor": "WAV Editor Options",
}


class SettingsDialog(QDialog):
    def __init__(
        self,
        category: str,
        parent: QWidget | None = None,
        *,
        settings: Preferences | None = None,
        drive: DriveSheet | None = None,
    ) -> None:
        super().__init__(parent)

        if category not in PAGE_FACTORIES:
            raise ValueError(f"Unknown settings category: {category}")

        self.category: SettingsCategory = category
        self.settings = settings if settings is not None else default_preferences()
        self.pages: dict[str, SettingsPage] = {}
        # Drive Options: the loaded drive's records, or the general values.
        self.drive_sheet = drive if drive is not None else DriveSheet()
        self.drive_pages: DrivePages | None = None

        self.setWindowTitle(TITLES[self.category])
        self.setModal(True)
        self.resize(760, 650)
        self.setMinimumSize(640, 500)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)

        tab_pages: list[tuple[str, QWidget]] = []

        pages: list[tuple[str, SettingsPage]]
        if self.category == "drive":
            # The drive's own values, shown over the general ones.
            source = self.settings.snapshot.with_changes(self.drive_sheet.values)
            pages = [(title, factory(source)) for title, factory in DRIVE_PAGES]
        else:
            pages = [
                (title, factory(self.settings))
                for title, factory in PAGE_FACTORIES[self.category]
            ]
        for title, page in pages:
            self.pages[title] = page

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(page)
            tab_pages.append((title, scroll))

        self.tabs = PropertyTabs(tab_pages)
        self.tabs.setObjectName("settings_tabs")
        layout.addWidget(self.tabs)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        if self.category == "drive":
            self.drive_pages = DrivePages(self, self.drive_sheet)

    @property
    def writer_offset(self) -> QSpinBox | None:
        """The Writer page's correction for the loaded drive, on Drive Options."""
        return self.drive_pages.writer_offset if self.drive_pages else None

    def show_page(self, title: str) -> None:
        """Open the sheet at one of its pages, such as "Write"."""
        titles = [self.tabs.tabText(index) for index in range(self.tabs.count())]
        self.tabs.setCurrentIndex(titles.index(title))

    def values(self) -> dict[str, SettingValue]:
        return {
            binding.key: binding.read()
            for page in self.pages.values()
            for binding in page.bindings
        }

    def accept(self) -> None:
        try:
            outputs = self.pages.get("Output Presets")
            values = self.values()
            if self.category == "eac":
                check_naming(self.settings.snapshot.with_changes(values))
                catalog_settings(self.settings.snapshot.with_changes(values))
                normalization_settings(self.settings.snapshot.with_changes(values))
                check_shortcuts(
                    self.settings.snapshot.with_changes(values).get,
                    shortcut_bindings().platform,
                    describe=command_labels().__getitem__,
                )
            if self.category == "compression":
                check_cover_name(self.settings.snapshot.with_changes(values))
            if self.category == "database":
                validate_export_line(str(values["database/export_line"]))
                server_address(str(values["metadata/lyrics/server"]))
                proxy_server(self.settings.snapshot.with_changes(values))
            additional_files: tuple[tuple[Path, bytes], ...] = ()
            if self.drive_pages is not None:
                additional_files = tuple(self.drive_pages.prepared_files(values))
            self.settings.update(
                values,
                additional_files=additional_files,
                outputs=outputs.output_presets()
                if isinstance(outputs, OutputPresetsPage)
                else None,
            )
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Could not save settings", str(exc))
            return

        apply_preferences(self.settings)
        super().accept()
