"""Staged setup preferences.

Drive probing is separate; FLAC is bundled with the application.
"""

from enum import IntEnum

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QRadioButton,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

from openaudiocopy.preferences import Preferences
from openaudiocopy.ui.availability import SETTINGS_PENDING, mark_unimplemented
from openaudiocopy.ui.storage import default_preferences
from openaudiocopy.ui.widgets.metadata_source import populate_sources

from .page import SettingValue


class SetupPage(IntEnum):
    WELCOME = 0
    DRIVES = 1
    EXTRACTION = 2
    ENCODER = 3
    METADATA = 4
    FILENAME = 5
    FINISH = 6


class _Page(QWizardPage):
    def __init__(self, title: str) -> None:
        super().__init__()

        self.setTitle(title)
        self.content = QVBoxLayout(self)
        self.content.setContentsMargins(10, 15, 10, 15)
        self.content.setSpacing(16)

    def paragraph(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        self.content.addWidget(label)

        return label


class WelcomePage(_Page):
    def __init__(self) -> None:
        super().__init__("Welcome to the OpenAudioCopy setup wizard!")

        self.paragraph(
            "This wizard guides you through the main setup options: drive preferences, "
            "external compression, metadata and filenames."
        )
        self.paragraph(
            "The first step is to choose between secure extractions and faster reads. "
            "Next you can choose an encoder preference and a naming scheme."
        )
        self.paragraph(
            "Click Finish to save your preferences. Configure the loaded drive "
            "separately with Detect Read Features and Configure AccurateRip."
        )
        self.paragraph("You can cancel at any time. No changes will take effect.")
        self.content.addStretch(1)


class DriveSelectionPage(_Page):
    def __init__(self) -> None:
        super().__init__("Drive Selection")

        self.paragraph("Please select the drives that you want to use for extraction.")
        self.paragraph("The drive below is demonstration data, not detected hardware.")

        self.drive = QCheckBox("Drive 1 — Demonstration CD drive")
        self.drive.setObjectName("configure_demo_drive")
        self.drive.setChecked(True)
        self.content.addWidget(self.drive)
        self.paragraph(
            "Leave it unchecked to keep the current drive preferences unchanged."
        )
        self.content.addStretch(1)

    def nextId(self) -> int:
        return SetupPage.EXTRACTION if self.drive.isChecked() else SetupPage.ENCODER


class ExtractionPage(_Page):
    def __init__(self, settings: Preferences) -> None:
        super().__init__("Extraction Preferences")

        self.paragraph("For this drive, what do you prefer?")
        self.paragraph(
            "You can choose between speed and accuracy. Secure mode provides error "
            "detection and correction; burst mode prioritizes speed."
        )

        self.accurate = QRadioButton("I prefer to have accurate results")
        self.fast = QRadioButton("Only speed is important")
        self.accurate.setObjectName("prefer_accuracy")
        self.fast.setObjectName("prefer_speed")

        is_burst = settings.get("drive/extraction/mode") == "burst"
        self.accurate.setChecked(not is_burst)
        self.fast.setChecked(is_burst)
        self.content.addWidget(self.accurate)
        self.content.addWidget(self.fast)

        self.paragraph(
            "Drive features and offsets remain unchanged. Detection will be available "
            "when the drive backend is connected."
        )
        self.content.addStretch(1)


class EncoderPage(_Page):
    def __init__(self) -> None:
        super().__init__("Encoder Selection")

        self.paragraph(
            "Besides uncompressed extraction, "
            "I would like to be able to compress my files"
        )
        self.options = QButtonGroup(self)

        self.mp3 = QRadioButton("MP3 (LAME, variable bitrate)")
        self.flac = QRadioButton("FLAC (around 6 MB/minute)")

        self.unchanged = QRadioButton(
            "nothing right now, I will configure it later manually"
        )

        for index, control in enumerate((self.mp3, self.flac, self.unchanged)):
            self.options.addButton(control, index)

        self.paragraph("with marginal quality losses (e.g. for portable players)")
        self.content.addWidget(self.mp3)
        self.paragraph("or for archiving purposes")
        self.content.addWidget(self.flac)
        self.content.addWidget(self.unchanged)
        self.unchanged.setChecked(True)
        self.paragraph(
            "FLAC and MP3 use bundled encoders. Compression Options lets you choose "
            "compression levels, additional output presets and an alternative "
            "encoder executable."
        )
        self.content.addStretch(1)


class MetadataPage(_Page):
    def __init__(self, settings: Preferences) -> None:
        super().__init__("Metadata Configuration")

        self.paragraph(
            "A metadata provider supplies album and track information for an audio CD. "
            "Select the provider to configure later in Metadata Options."
        )
        self.provider = QComboBox()
        populate_sources(self.provider, str(settings.get("metadata/provider/name")))

        self.content.addWidget(self.provider)
        self.paragraph("Contact email or website for MusicBrainz:")

        self.email = QLineEdit()
        current_email = settings.get("metadata/musicbrainz/contact")

        if isinstance(current_email, str):
            self.email.setText(current_email)

        self.email.setObjectName("metadata_email")
        self.content.addWidget(self.email)
        self.provider.currentIndexChanged.connect(
            lambda: self.email.setEnabled(self.provider.currentData() == "musicbrainz")
        )
        self.email.setEnabled(self.provider.currentData() == "musicbrainz")
        self.paragraph("Your choices take effect when you finish setup.")
        self.content.addStretch(1)


NAMING_CHOICES = (
    ("Leave naming scheme unchanged", None),
    ("03 - Dancing Queen", "%tracknr2% - %title%"),
    ("ABBA - 03 - Dancing Queen", "%artist% - %tracknr2% - %title%"),
    (
        "ABBA / Number Ones / 03 - Dancing Queen",
        "%albumartist%/%albumtitle%/%tracknr2% - %title%",
    ),
)


class FilenamePage(_Page):
    def __init__(self) -> None:
        super().__init__("Filename Configuration")

        self.paragraph(
            "The following list shows common naming schemes. You can change the full "
            "scheme later in OAC Options."
        )
        self.paragraph(
            'Imagine the album "Number Ones" by "ABBA" is inserted. '
            'Track 3 is "Dancing Queen". '
            "Choose a naming scheme using that example, "
            "or leave the current configuration unchanged."
        )

        self.naming = QComboBox()
        self.naming.setObjectName("naming_scheme")

        for label, _ in NAMING_CHOICES:
            self.naming.addItem(label)

        self.content.addWidget(self.naming)
        self.paragraph("No folders or audio files are created by this wizard.")
        self.content.addStretch(1)

    def selected_scheme(self) -> str | None:
        return NAMING_CHOICES[self.naming.currentIndex()][1]


class FinishPage(_Page):
    def __init__(self) -> None:
        super().__init__("Done!")

        self.paragraph(
            "The basic preferences are ready. You can change them and explore more "
            "options in the settings dialogs at any time."
        )
        self.paragraph(
            "Click Finish to save these preferences. Use the extraction commands "
            "to write WAV or FLAC files from a loaded audio disc."
        )
        self.summary = self.paragraph("")
        self.content.addStretch(1)


class ConfigurationWizard(QWizard):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        settings: Preferences | None = None,
    ) -> None:
        super().__init__(parent)

        self.settings = settings if settings is not None else default_preferences()

        self.setWindowTitle("Configuration Wizard")
        self.setWizardStyle(QWizard.WizardStyle.ClassicStyle)
        self.setModal(True)
        self.resize(720, 530)

        self.setButtonText(QWizard.WizardButton.BackButton, "< Back")
        self.setButtonText(QWizard.WizardButton.NextButton, "Next >")
        self.setButtonText(QWizard.WizardButton.FinishButton, "Finish")

        self.drives = DriveSelectionPage()
        self.extraction = ExtractionPage(self.settings)
        self.encoder = EncoderPage()
        self.metadata = MetadataPage(self.settings)
        self.filename = FilenamePage()
        self.finish_page = FinishPage()

        for identifier, page in (
            (SetupPage.WELCOME, WelcomePage()),
            (SetupPage.DRIVES, self.drives),
            (SetupPage.EXTRACTION, self.extraction),
            (SetupPage.ENCODER, self.encoder),
            (SetupPage.METADATA, self.metadata),
            (SetupPage.FILENAME, self.filename),
            (SetupPage.FINISH, self.finish_page),
        ):
            self.setPage(identifier, page)

        self.currentIdChanged.connect(self._page_changed)

        for control in self.findChildren(QWidget):
            if isinstance(control, (QCheckBox, QRadioButton, QComboBox, QLineEdit)):
                mark_unimplemented(control, SETTINGS_PENDING)
        mark_unimplemented(self.metadata.provider, "")
        mark_unimplemented(self.metadata.email, "")

    def pending_values(self) -> dict[str, SettingValue]:
        values: dict[str, SettingValue] = {
            "metadata/provider/name": str(self.metadata.provider.currentData()),
            "metadata/musicbrainz/contact": self.metadata.email.text(),
        }

        if self.drives.drive.isChecked():
            values["drive/extraction/mode"] = (
                "burst" if self.extraction.fast.isChecked() else "secure"
            )

        scheme = self.filename.selected_scheme()

        if scheme is not None:
            folder, _, filename = scheme.rpartition("/")
            values["naming/scheme"] = filename
            values["naming/folder"] = folder

        return values

    def _page_changed(self, identifier: int) -> None:
        if identifier == SetupPage.FINISH:
            mode = "Burst mode" if self.extraction.fast.isChecked() else "Secure mode"

            if not self.drives.drive.isChecked():
                mode = "Unchanged"

            encoder = "Unchanged"

            if self.encoder.flac.isChecked():
                encoder = "FLAC"
            elif self.encoder.mp3.isChecked():
                encoder = "MP3"

            self.finish_page.summary.setText(
                f"Drive preference: {mode}\nEncoder preference: {encoder}\n"
                f"Metadata provider: {self.metadata.provider.currentText()}\n"
                f"Filename: {self.filename.naming.currentText()}"
            )

    def accept(self) -> None:
        if self.currentId() != SetupPage.FINISH:
            return

        try:
            from openaudiocopy.core.models.encoding import (
                FlacSettings,
                Mp3Settings,
                OutputPreset,
            )

            outputs = None
            if self.encoder.flac.isChecked() or self.encoder.mp3.isChecked():
                flac = self.encoder.flac.isChecked()
                outputs = (
                    OutputPreset(
                        identifier="flac" if flac else "mp3",
                        name="FLAC" if flac else "MP3",
                        settings=FlacSettings() if flac else Mp3Settings(),
                    ),
                )
            self.settings.update(self.pending_values(), outputs=outputs)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "Could not save settings", str(exc))
            return

        super().accept()
