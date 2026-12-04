"""Setup forms; operations and persistence belong to the setup service."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
    QWizardPage,
)

from openaudiocopy.application.setup import SetupDrive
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


class DrivePage(SetupForm):
    def __init__(self) -> None:
        super().__init__("Drives")
        self.selector = QComboBox()
        self.selector.setAccessibleName("Drive to configure")
        self.refresh = QPushButton("Refresh")
        row = QHBoxLayout()
        row.addWidget(self.selector, 1)
        row.addWidget(self.refresh)
        self.content.addLayout(row)

        self.name = QLineEdit()
        self.name.setMaxLength(80)
        self.name.setPlaceholderText("e.g. Upper drive")
        self.location = QLabel()
        self.location.setTextFormat(Qt.TextFormat.PlainText)
        self.location.setWordWrap(True)
        self.location.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        form = QFormLayout()
        form.addRow("Name in OpenAudioCopy:", self.name)
        form.addRow("Connection:", self.location)
        self.content.addLayout(form)
        self.name_help = self.paragraph(
            "Names belong to this connection. "
            "Identify the drive again if you move or replace it."
        )
        self.open_tray = QPushButton("Identify — open tray")
        self.close_tray = QPushButton("Close tray")
        row = QHBoxLayout()
        row.addWidget(self.open_tray)
        row.addWidget(self.close_tray)
        row.addStretch()
        self.content.addLayout(row)

        self.detect = QPushButton("Detect read features")
        self.lookup = QPushButton("Look up read offset")
        row = QHBoxLayout()
        row.addWidget(self.detect)
        row.addWidget(self.lookup)
        row.addStretch()
        self.content.addLayout(row)
        self.results = self.paragraph(
            "No drive selected. You can finish setup without a CD drive."
        )
        self.test_details = self.paragraph("")
        self.test_details.hide()
        self.show_test_details = QPushButton("Test details")
        self.show_test_details.setCheckable(True)
        self.show_test_details.hide()
        self.content.addWidget(self.show_test_details)
        self.show_test_details.toggled.connect(self.test_details.setVisible)
        self.detail = self.paragraph("")
        self.content.addStretch()

    def display(self, item: SetupDrive | None) -> None:
        self.show_test_details.setChecked(False)
        self.show_test_details.setVisible(
            item is not None and item.features is not None
        )
        self.test_details.clear()
        for control in (
            self.name,
            self.open_tray,
            self.close_tray,
            self.detect,
            self.lookup,
        ):
            control.setEnabled(item is not None)
        if item is None:
            self.location.clear()
            self.name.clear()
            self.results.setText(
                "No drive selected. You can finish setup without a CD drive."
            )
            self.detail.clear()
            return
        self.name.setText(item.name)
        self.location.setText(item.listing.info.identifier)
        self.name_help.setText(
            "This connection name lasts until the drive disconnects "
            "or the Mac restarts."
            if item.listing.info.identifier.startswith("macos:")
            else "Names belong to this connection. "
            "Identify the drive again if you move or replace it."
        )
        self.detect.setEnabled(item.listing.media_present)
        self.lookup.setEnabled(item.identity is not None)
        lines = [
            "CD present"
            if item.listing.media_present
            else "No CD — read tests can wait"
        ]
        if item.identity is not None:
            lines.append(f"Firmware: {item.identity.firmware}")
        if item.features is None:
            lines.append("Read features: not tested")
        else:
            result = item.features.detection
            details = []
            for title, finding in (
                ("Audio caching", result.cache.caching),
                ("Accurate stream", result.accurate_stream),
                ("C2 support", result.c2_support),
            ):
                lines.append(f"{title}: {finding.outcome.value.capitalize()}")
                details.append(f"{title}: {finding.reason}")
            options = item.features.options
            changed = [
                name
                for name, value in (
                    ("accurate stream", options.accurate_stream),
                    ("audio caching", options.caches_audio),
                )
                if value is not None
            ]
            choices = "C2 used" if options.use_c2 else "C2 not used"
            if changed:
                choices += "; changed by you: " + ", ".join(changed)
            details.append(f"Reading choices: {choices}")
            self.test_details.setText("\n".join(details))
        lines.append(
            "Offset: " + (item.offset.description if item.offset else "not configured")
        )
        self.results.setText("\n".join(lines))
        self.detail.setText(item.detail)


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
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(self.summary)
        self.summary.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.content.addWidget(scroll)
