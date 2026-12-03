"""EAC-style property dialogs with staged, portable UI preferences."""

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.layout.settings import GapAccuracy, GapMethod, GapSettings
from openaudiocopy.core.models.recovery import SecureSettings
from openaudiocopy.library.export_lines import validate_export_line
from openaudiocopy.preferences import Preferences
from openaudiocopy.preferences.catalog import catalog_settings
from openaudiocopy.preferences.network import proxy_server
from openaudiocopy.preferences.normalization import normalization_settings
from openaudiocopy.ui.storage import default_preferences
from openaudiocopy.ui.theme import apply_preferences

from . import database, drive, eac, editor
from .outputs import OutputPresetsPage
from .page import SettingsPage, SettingValue
from .tabs import PropertyTabs

type SettingsCategory = Literal["eac", "drive", "compression", "database", "editor"]
type PageFactory = Callable[[Preferences], SettingsPage]

PAGE_FACTORIES: dict[SettingsCategory, tuple[tuple[str, PageFactory], ...]] = {
    "editor": (("Editor", editor.editor),),
    "eac": (
        ("Extraction", eac.extraction),
        ("General", eac.general),
        ("Tools", eac.tools),
        ("Normalize", eac.normalize),
        ("Filename", eac.filename),
        ("Catalog", eac.catalog),
        ("Directories", eac.directories),
        ("Write", eac.write),
        ("Audio Plugins", eac.audio_plugins),
    ),
    "drive": (
        ("Extraction Method", drive.extraction_method),
        ("Drive", drive.drive),
        ("Offset / Speed", drive.offset),
        ("Gap Detection", drive.gaps),
        ("Writer", drive.writer),
    ),
    "compression": (("Output Presets", OutputPresetsPage),),
    "database": (
        ("Metadata Provider", database.provider),
        ("Proxy", database.proxy),
        ("Export", database.export),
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
        hardware_features: Callable[[], None] | None = None,
        hardware_settings: SecureSettings | None = None,
        hardware_offset: Callable[[], None] | None = None,
        offset_frames: int | None = None,
        selectable_speeds: tuple[int, ...] | None = None,
        prepare_read_features: (
            Callable[[bool, bool, bool], tuple[Path, bytes]] | None
        ) = None,
        c2_returned: bool = False,
        gap_settings: GapSettings | None = None,
        prepare_gap_settings: Callable[[GapSettings], tuple[Path, bytes]] | None = None,
        writer_calibration: Callable[[], None] | None = None,
        writer_features: Callable[[], None] | None = None,
        writer_offset_frames: int | None = None,
        prepare_writer_offset: Callable[[int], tuple[Path, bytes]] | None = None,
    ) -> None:
        super().__init__(parent)

        if category not in PAGE_FACTORIES:
            raise ValueError(f"Unknown settings category: {category}")

        self.category: SettingsCategory = category
        self.settings = settings if settings is not None else default_preferences()
        self.pages: dict[str, SettingsPage] = {}
        self._prepare_gap_settings = prepare_gap_settings
        self._prepare_writer_offset = prepare_writer_offset
        self._prepare_read_features = prepare_read_features
        self._read_features: tuple[bool, bool, bool] | None = None
        self._writer_offset_frames = (
            writer_offset_frames if writer_offset_frames is not None else 0
        )
        # The Writer page's correction for the selected drive, on Drive Options.
        self.writer_offset: QSpinBox | None = None

        self.setWindowTitle(TITLES[self.category])
        self.setModal(True)
        self.resize(760, 650)
        self.setMinimumSize(640, 500)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)

        tab_pages: list[tuple[str, QWidget]] = []

        for title, factory in PAGE_FACTORIES[self.category]:
            page = factory(self.settings)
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
            writer_page = self.pages["Writer"]
            features_button = writer_page.findChild(QPushButton, "writer_features")
            assert features_button is not None
            features_button.setEnabled(writer_features is not None)
            if writer_features is not None:
                features_button.clicked.connect(writer_features)
            writer_button = writer_page.findChild(QPushButton, "writer_calibration")
            assert writer_button is not None
            writer_button.setEnabled(writer_calibration is not None)
            if writer_calibration is not None:
                writer_button.clicked.connect(writer_calibration)
            self.writer_offset = writer_page.findChild(QSpinBox, "writer_offset")
            assert self.writer_offset is not None
            self.writer_offset.setValue(self._writer_offset_frames)
            self.writer_offset.setEnabled(prepare_writer_offset is not None)
            self.writer_offset.setToolTip(
                "Saved for this drive and firmware only."
                if prepare_writer_offset is not None
                else "Select an identified drive to save its writer correction."
            )
            if gap_settings is not None:
                gap_page = self.pages["Gap Detection"]
                for key, value, choices in (
                    ("method", gap_settings.method, tuple(GapMethod)),
                    ("accuracy", gap_settings.accuracy, tuple(GapAccuracy)),
                ):
                    control = gap_page.controls[key]
                    assert isinstance(control, QComboBox)
                    control.setCurrentIndex(choices.index(value))
            offset_page = self.pages["Offset / Speed"]
            button = offset_page.findChild(QPushButton, "configure_offset")
            assert button is not None
            button.setEnabled(hardware_offset is not None)
            if hardware_offset is not None:
                button.clicked.connect(hardware_offset)
            if offset_frames is not None:
                self._set_hardware_offset(offset_frames)
            if selectable_speeds is not None:
                drive.show_selectable_speeds(offset_page, selectable_speeds)
            page = self.pages["Extraction Method"]
            button = page.findChild(QPushButton, "detect_read_features")
            assert button is not None
            button.setEnabled(hardware_features is not None)
            if hardware_features is not None:
                button.clicked.connect(hardware_features)
            if hardware_settings is not None:
                values = {
                    "accurate_stream": not hardware_settings.align_reads,
                    "audio_cache": hardware_settings.bypass_cache,
                    "c2_errors": hardware_settings.use_c2,
                }
                self._read_features = (
                    values["accurate_stream"],
                    values["audio_cache"],
                    values["c2_errors"],
                )
                # As in EAC, detection fills the boxes in and the user may
                # change them, once the drive has a detection to save them
                # with. C2 is offered only where the drive returns it.
                locked = list(values)
                if prepare_read_features is not None:
                    locked = [] if c2_returned else ["c2_errors"]

                for key, value in values.items():
                    control = page.controls[key]
                    assert isinstance(control, QCheckBox)
                    control.setChecked(value)
                    if key in locked:
                        control.setEnabled(False)
                        control.setToolTip(
                            "Run Detect Read Features for this drive to set "
                            "its features."
                        )
                    else:
                        control.setToolTip("Saved for this drive.")
                page.bindings = [
                    binding
                    for binding in page.bindings
                    if binding.key.rsplit("/", 1)[-1] not in values
                ]

                def keep_locked_features_readonly() -> None:
                    for key in locked:
                        page.controls[key].setEnabled(False)

                for radio in page.findChildren(QRadioButton):
                    radio.toggled.connect(keep_locked_features_readonly)

    def _set_hardware_offset(self, frames: int) -> None:
        from PySide6.QtWidgets import QSpinBox

        page = self.pages["Offset / Speed"]
        read = page.controls["read_samples"]
        assert isinstance(read, QSpinBox)
        read.setValue(frames)
        for key in (
            "read_samples",
            "combined_samples",
            "read_offset",
            "combined_offset",
        ):
            page.controls[key].setEnabled(False)
            page.controls[key].setToolTip(
                "Hardware corrections use per-drive settings. "
                "Open Configure drive offset."
            )
        page.bindings = [
            item
            for item in page.bindings
            if item.key.rsplit("/", 1)[-1]
            not in ("read_samples", "combined_samples", "mode")
        ]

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
                catalog_settings(self.settings.snapshot.with_changes(values))
                normalization_settings(self.settings.snapshot.with_changes(values))
            if self.category == "database":
                validate_export_line(str(values["database/export_line"]))
                proxy_server(self.settings.snapshot.with_changes(values))
            gap_settings = None
            if self.category == "drive" and self._prepare_gap_settings is not None:
                gap_settings = GapSettings(
                    GapMethod(str(values.pop("drive/gaps/method"))),
                    GapAccuracy(str(values.pop("drive/gaps/accuracy"))),
                )
            additional_files = ()
            if gap_settings is not None and self._prepare_gap_settings is not None:
                additional_files = (self._prepare_gap_settings(gap_settings),)
            if (
                self.writer_offset is not None
                and self._prepare_writer_offset is not None
            ):
                writer_frames = self.writer_offset.value()
                if writer_frames != self._writer_offset_frames:
                    additional_files += (self._prepare_writer_offset(writer_frames),)
            if (
                self.category == "drive"
                and self._prepare_read_features is not None
                and self._read_features is not None
            ):
                controls = self.pages["Extraction Method"].controls
                chosen = []
                for key in ("accurate_stream", "audio_cache", "c2_errors"):
                    control = controls[key]
                    assert isinstance(control, QCheckBox)
                    chosen.append(control.isChecked())
                if tuple(chosen) != self._read_features:
                    additional_files += (self._prepare_read_features(*chosen),)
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
