"""Setup forms; operations and persistence belong to the setup service."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
    QWizardPage,
)

from openaudiocopy.application.setup import SetupDrive
from openaudiocopy.application.setup.review import (
    ReviewSection,
    feature_rows,
    offset_text,
)
from openaudiocopy.devices.hardware.detection.model import DriveRecord
from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.availability import mark_unimplemented

from .eac import directories
from .page import Binding, SettingsPage


class SetupForm(QWizardPage):
    def __init__(self, title: str, widget: QWidget | None = None) -> None:
        super().__init__()
        self.setTitle(title)
        self.body = QWidget(self)
        self.header = QVBoxLayout()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addLayout(self.header)
        outer.addWidget(self.body, 1)
        self.content = QVBoxLayout(self.body)
        self.content.setContentsMargins(4, 12, 4, 4)
        self.content.setSpacing(12)
        if widget is not None:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setWidget(widget)
            self.content.addWidget(scroll)

    def paragraph(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        self.content.addWidget(label)
        return label


class EacImportPage(SetupForm):
    """Offers EAC's profiles and CD database. Each button opens the same window
    as its menu command, which saves when it closes, before Finish."""

    def __init__(self) -> None:
        super().__init__("Data from EAC")
        self.import_profile = QPushButton("Import EAC Profile...")
        self.import_database = QPushButton("Import EAC Database...")
        self.result = QLabel()
        self.result.setObjectName("eac_import_result")
        self.result.setWordWrap(True)
        where = QLabel(
            "EAC keeps profiles in %APPDATA%\\EAC\\Profiles and its CD database "
            "in %APPDATA%\\EAC\\CDDB.sdf."
        )
        where.setWordWrap(True)
        where.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        buttons = QHBoxLayout()
        buttons.addWidget(self.import_profile)
        buttons.addWidget(self.import_database)
        buttons.addStretch()

        self.paragraph(
            "Coming from Exact Audio Copy? Import your profiles and CD database, "
            "or skip this page. Imports are saved right away."
        )
        self.content.addLayout(buttons)
        self.content.addWidget(where)
        self.content.addWidget(self.result)
        self.content.addStretch()

    def offer(self, available: bool) -> None:
        """Without the main window's stores there is nothing to import into."""
        self.import_profile.setEnabled(available)
        self.import_database.setEnabled(available)


class DrivePage(SetupForm):
    """One drive at a time: its name, its read features and its read offset,
    as EAC's wizard shows a drive's feature results."""

    def __init__(self) -> None:
        super().__init__("Drives")
        self.selector = QComboBox()
        self.selector.setAccessibleName("Drive to configure")
        self.refresh = QPushButton("Refresh")
        self.open_tray = QPushButton("Open Tray")
        self.open_tray.setToolTip("Open the selected drive's tray to tell it apart")
        self.close_tray = QPushButton("Close Tray")
        self.name = QLineEdit()
        self.name.setMaxLength(80)
        self.name.setPlaceholderText("e.g. Upper drive")
        self.name.setToolTip(NAME_HELP)
        self.firmware = _value()
        self.disc = _value()

        self.features = QGroupBox("Read features")
        self.feature_values = {label: _value() for label, _ in feature_rows(None)}
        self.detect = QPushButton("Detect Read Features...")
        self.show_test_details = QPushButton("Details...")
        self.offset_box = QGroupBox("Read offset")
        self.offset = _value()
        self.lookup = QPushButton("Look Up Offset")
        self.lookup.setToolTip(
            "Find this drive's correction in the AccurateRip database"
        )
        self.detail = self.paragraph("")
        self._test_details = ""

        drive_row = QHBoxLayout()
        drive_row.addWidget(self.selector, 1)
        drive_row.addWidget(self.refresh)
        tray_row = QHBoxLayout()
        tray_row.addWidget(self.open_tray)
        tray_row.addWidget(self.close_tray)
        tray_row.addStretch()
        form = QFormLayout()
        form.addRow("Drive:", drive_row)
        form.addRow("", tray_row)
        form.addRow("Name:", self.name)
        form.addRow("Firmware:", self.firmware)
        form.addRow("Disc:", self.disc)
        self.content.insertLayout(0, form)

        grid = QFormLayout(self.features)
        for label, value in self.feature_values.items():
            grid.addRow(label, value)
        buttons = QHBoxLayout()
        buttons.addWidget(self.detect)
        buttons.addWidget(self.show_test_details)
        buttons.addStretch()
        grid.addRow(buttons)
        self.content.insertWidget(1, self.features)

        offset_form = QFormLayout(self.offset_box)
        offset_form.addRow("Correction:", self.offset)
        lookup_row = QHBoxLayout()
        lookup_row.addWidget(self.lookup)
        lookup_row.addStretch()
        offset_form.addRow(lookup_row)
        self.content.insertWidget(2, self.offset_box)
        self.content.addStretch()

        self.show_test_details.clicked.connect(self._show_test_details)

        self.display(None)

    @property
    def test_details(self) -> str:
        """Why each read feature was found as it was."""
        return self._test_details

    def display(self, item: SetupDrive | None) -> None:
        for control in (self.name, self.open_tray, self.close_tray):
            control.setEnabled(item is not None)
        self.features.setEnabled(item is not None)
        self.offset_box.setEnabled(item is not None)
        self.selector.setToolTip("" if item is None else item.listing.info.identifier)

        record = None if item is None else item.features
        for label, value in feature_rows(record):
            self.feature_values[label].setText(value)
        self._test_details = "" if record is None else _test_details(record)
        self.show_test_details.setEnabled(record is not None)

        if item is None:
            self.name.clear()
            self.firmware.setText("—")
            self.disc.setText("—")
            self.offset.setText("—")
            self.detail.setText(
                "No drive selected. You can finish setup without a CD drive."
            )
            return

        self.name.setText(item.name)
        self.name.setToolTip(
            MAC_NAME_HELP
            if item.listing.info.identifier.startswith("macos:")
            else NAME_HELP
        )
        self.firmware.setText(
            item.identity.firmware if item.identity is not None else "Unknown"
        )
        present = item.listing.media_present
        self.disc.setText("CD inserted" if present else "No CD")
        self.detect.setEnabled(present)
        self.detect.setToolTip(
            "" if present else "Insert an audio CD to detect features"
        )
        self.lookup.setEnabled(item.identity is not None)
        self.offset.setText(offset_text(item.offset))
        self.detail.setText(item.detail)

    def _show_test_details(self) -> None:
        box = QMessageBox(
            QMessageBox.Icon.Information,
            "Read Features",
            self._test_details,
            QMessageBox.StandardButton.Ok,
            self,
        )
        box.exec()


NAME_HELP = (
    "A name of your own for this drive. It belongs to the connection, so "
    "identify the drive again after moving or replacing it."
)
MAC_NAME_HELP = (
    "A name of your own for this drive. It lasts until the drive disconnects "
    "or the Mac restarts."
)


def _value() -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _test_details(record: DriveRecord) -> str:
    """What each test found, one line per feature."""
    detection = record.detection
    return "\n\n".join(
        f"{title}: {finding.reason}"
        for title, finding in (
            ("Accurate stream", detection.accurate_stream),
            ("Audio cache", detection.cache.caching),
            ("C2 error information", detection.c2_support),
        )
    )


class ReadingPage(SettingsPage):
    def __init__(self, settings: Preferences) -> None:
        super().__init__(settings, "drive/extraction")
        self.mode = QComboBox()
        for label, value in (
            ("Secure", "secure"),
            ("Paranoid", "paranoid"),
            ("Fast", "fast"),
            ("Burst", "burst"),
        ):
            self.mode.addItem(label, value)
        selected = str(settings.get("drive/extraction/mode"))
        self.mode.setCurrentIndex(self.mode.findData(selected))
        self._register("mode", self.mode, lambda: str(self.mode.currentData()))
        mark_unimplemented(self.mode, "")
        self.row("Reading mode:", self.mode)
        self.label("Secure reading uses the saved results and choices for each drive.")
        for key, label in (
            ("verification/online", "Look up AccurateRip results online"),
            ("verification/ctdb", "Verify with CUETools DB"),
        ):
            control = QCheckBox(label)
            control.setChecked(bool(settings.get(key)))
            self.bindings.append(Binding(key, control.isChecked))
            self.content.addWidget(control)
        self.finish()


NAMING_CHOICES = (
    ("Current naming", None),
    # EAC's default scheme.
    ("03 Northern Lights", "%tracknr2% %title%"),
    ("03 - Northern Lights", "%tracknr2% - %title%"),
    ("Artist - 03 - Northern Lights", "%artist% - %tracknr2% - %title%"),
    (
        "Artist / Album / 03 - Northern Lights",
        "%albumartist%/%albumtitle%/%tracknr2% - %title%",
    ),
)


class FilenamePage(SettingsPage):
    def __init__(self, settings: Preferences) -> None:
        super().__init__(settings, "naming")
        self.naming = QComboBox()
        self.naming.addItems([label for label, _ in NAMING_CHOICES])
        self.row("Example:", self.naming)
        self.folder = self.field("folder")
        self.filename = self.field("scheme")
        self._original_naming = (self.folder.text(), self.filename.text())
        self.form(("Album folders:", self.folder), ("Track filename:", self.filename))
        self.destination = directories(settings)
        self.content.addWidget(self.destination)
        self.bindings.extend(self.destination.bindings)
        self.naming.currentIndexChanged.connect(self._choose)

    def _choose(self, index: int) -> None:
        scheme = NAMING_CHOICES[index][1]
        if scheme is None:
            folder, filename = self._original_naming
        else:
            folder, _, filename = scheme.rpartition("/")

        self.folder.setText(folder)
        self.filename.setText(filename)


class ReviewPage(SetupForm):
    def __init__(self) -> None:
        super().__init__("Review setup")
        self.sections: tuple[ReviewSection, ...] = ()
        self._shown = QWidget()
        self._layout = QVBoxLayout(self._shown)
        self._layout.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self._shown)
        self.content.addWidget(scroll)

    def display(self, sections: tuple[ReviewSection, ...]) -> None:
        self.sections = sections
        while (item := self._layout.takeAt(0)) is not None:
            if (widget := item.widget()) is not None:
                widget.deleteLater()

        for section in sections:
            box = QGroupBox(section.title)
            form = QFormLayout(box)
            for label, value in section.rows:
                shown = _value()
                shown.setText(value)
                shown.setWordWrap(True)
                form.addRow(label, shown)
            self._layout.addWidget(box)
        self._layout.addStretch()

    def value(self, section: str, label: str) -> str:
        """The value shown for one row of a section."""
        for item in self.sections:
            if item.title == section:
                return dict(item.rows)[label]
        raise KeyError(section)
