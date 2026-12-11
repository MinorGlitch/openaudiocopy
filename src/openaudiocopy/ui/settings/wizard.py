"""Worker-driven configuration wizard with one reviewed, grouped save."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import IntEnum

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QLabel,
    QProgressBar,
    QPushButton,
    QWidget,
    QWizard,
)

from openaudiocopy.application.setup import SetupDrive, SetupService
from openaudiocopy.application.setup.review import drive_title, review
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware.detection.model import DetectionProgress
from openaudiocopy.devices.hardware.interfaces import DeviceListing
from openaudiocopy.devices.names import drive_key, validate_name
from openaudiocopy.preferences import Profile
from openaudiocopy.preferences.beginner import (
    BEGINNER_DRIVE_VALUES,
    BEGINNER_MODE,
    BEGINNER_VALUES,
    turned_on,
)
from openaudiocopy.preferences.fields import SettingValue
from openaudiocopy.ui.drive_detection import progress_text
from openaudiocopy.ui.task_runner import TaskResult, TaskRunner

from .database import ProviderPage
from .outputs import OutputPresetsPage
from .setup_pages import (
    DrivePage,
    EacImportPage,
    FilenamePage,
    ReadingPage,
    ReviewPage,
    SetupForm,
)


class SetupPage(IntEnum):
    WELCOME = 0
    EAC_IMPORT = 1
    DRIVES = 2
    EXTRACTION = 3
    ENCODER = 4
    METADATA = 5
    FILENAME = 6
    FINISH = 7


@dataclass(frozen=True, slots=True)
class EacImports:
    """The main window's import commands, given the wizard as their parent and
    a callback that reports what each import saved."""

    profile: Callable[[QWidget, Callable[[str], None]], None]
    database: Callable[[QWidget, Callable[[str], None]], None]


class ConfigurationWizard(QWizard):
    progress = Signal(object)
    owns_drive_setup = True

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        service: SetupService,
        eac_imports: EacImports | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.eac_imports = eac_imports
        self.settings = service.settings
        self.runner = TaskRunner(self)
        self._closing = False
        self._stopping = False
        self._operation = ""
        self._drives: dict[str, SetupDrive] = {}
        self._selected: str | None = None
        self._reviewed: Profile | None = None
        self._reviewed_drives: tuple[SetupDrive, ...] = ()
        self._discovered = False
        self.discovered_drives: tuple[DeviceListing, ...] = ()

        self.setWindowTitle("Configuration Wizard")
        self.setWizardStyle(QWizard.WizardStyle.ClassicStyle)
        self.resize(850, 700)
        self.eac_import = EacImportPage()
        self.drives = DrivePage()
        self.extraction = ReadingPage(self.settings)
        self.encoder = OutputPresetsPage(self.settings)
        self.metadata = ProviderPage(self.settings)
        self.filename = FilenamePage(self.settings)
        self.finish_page = ReviewPage()
        # As in EAC, a first setup offers beginner mode already chosen.
        self.beginner = QCheckBox(
            "I am a beginner, make all options as easy as possible"
        )
        self.beginner.setChecked(
            bool(self.settings.get(BEGINNER_MODE))
            or not self.settings.get("general/setup_completed")
        )
        self.beginner.setToolTip(
            "Beginner mode hides advanced commands, option pages and options. "
            "It can be turned off on the Tools page of OAC Options."
        )
        self.finish_page.content.addWidget(self.beginner)
        # Finish turned beginner mode on; the drives' records follow it.
        self.beginner_turned_on = False
        welcome = SetupForm("Set up OpenAudioCopy")
        welcome.paragraph("Choose your drives, output formats and metadata provider.")
        welcome.paragraph(
            "Read tests need an audio CD. You can skip them and return here later."
        )
        welcome.paragraph(
            "Preferences are saved only when you click Finish. "
            "Opening a tray takes effect immediately."
        )
        welcome.content.addStretch()
        for identifier, page in (
            (SetupPage.WELCOME, welcome),
            (SetupPage.EAC_IMPORT, self.eac_import),
            (SetupPage.DRIVES, self.drives),
            (
                SetupPage.EXTRACTION,
                SetupForm("Reading and verification", self.extraction),
            ),
            (SetupPage.ENCODER, SetupForm("Output formats", self.encoder)),
            (SetupPage.METADATA, SetupForm("Metadata", self.metadata)),
            (SetupPage.FILENAME, SetupForm("Files and folders", self.filename)),
            (SetupPage.FINISH, self.finish_page),
        ):
            self.setPage(identifier, page)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.activity = QProgressBar()
        self.activity.setRange(0, 0)
        self.activity.setTextVisible(False)
        welcome.header.addWidget(self.status)
        welcome.header.addWidget(self.activity)
        self.stop = QPushButton("Stop")
        self.setButton(QWizard.WizardButton.CustomButton1, self.stop)
        self.setOption(QWizard.WizardOption.HaveCustomButton1, True)

        self.currentIdChanged.connect(self._page_changed)
        self.eac_import.import_profile.clicked.connect(self._import_profile)
        self.eac_import.import_database.clicked.connect(self._import_database)
        self.drives.refresh.clicked.connect(self.refresh)
        self.drives.selector.currentIndexChanged.connect(self._select)
        self.drives.name.textEdited.connect(self._rename)
        self.drives.detect.clicked.connect(self.detect)
        self.drives.lookup.clicked.connect(self.lookup)
        self.drives.open_tray.clicked.connect(lambda: self.move_tray(opened=True))
        self.drives.close_tray.clicked.connect(lambda: self.move_tray(opened=False))
        self.stop.clicked.connect(self._stop)
        self.progress.connect(self._progress)
        self.runner.completed.connect(self._finished)
        self.drives.display(None)
        self.eac_import.offer(eac_imports is not None)
        self._controls()

    @property
    def configured_drives(self) -> tuple[SetupDrive, ...]:
        return self._reviewed_drives

    @property
    def busy(self) -> bool:
        return self.runner.busy

    def _controls(self) -> None:
        for identifier in self.pageIds():
            page = self.page(identifier)
            if isinstance(page, SetupForm):
                page.body.setEnabled(not self.busy)
            elif page is not None:
                page.setEnabled(not self.busy)
        for button in (
            QWizard.WizardButton.BackButton,
            QWizard.WizardButton.NextButton,
        ):
            self.button(button).setEnabled(not self.busy)
        self.button(QWizard.WizardButton.FinishButton).setEnabled(
            not self.busy and self._reviewed is not None
        )
        self.stop.setVisible(self.busy and self._operation != "save")
        self.stop.setEnabled(not self._stopping)
        self.activity.setVisible(self.busy)

    def _progress(self, update: DetectionProgress) -> None:
        if self.busy and not self._stopping and not self._closing:
            self.status.setText(progress_text(update))

    def _stop(self) -> None:
        self._stopping = True
        self.runner.cancel()
        self.status.setText("Stopping after the current drive command…")
        self._controls()

    def _start(
        self, name: str, action: Callable[[CancellationToken], object], status: str
    ) -> None:
        if self.busy or self._closing:
            return
        self._operation = name
        self._stopping = False
        self.status.setText(status)
        self.runner.start(action)
        self._controls()

    def _import_profile(self) -> None:
        if self.eac_imports is not None and not self.busy:
            self.eac_imports.profile(self, self.eac_import.result.setText)

    def _import_database(self) -> None:
        if self.eac_imports is not None and not self.busy:
            self.eac_imports.database(self, self.eac_import.result.setText)

    def refresh(self) -> None:
        self._start("discover", self.service.discover, "Looking for drives…")

    def _select(self) -> None:
        value = self.drives.selector.currentData()
        self._selected = value if isinstance(value, str) else None
        self.drives.display(self._drives.get(self._selected or ""))

    def _rename(self, text: str) -> None:
        if self._selected is None or self.busy:
            return
        try:
            name = validate_name(text)
        except ValueError as error:
            self.status.setText(str(error))
            return
        item = replace(self._drives[self._selected], name=name)
        self._drives[self._selected] = item
        with QSignalBlocker(self.drives.selector):
            self.drives.selector.setItemText(
                self.drives.selector.currentIndex(),
                self._label(item),
            )

    def _label(self, item: SetupDrive) -> str:
        label = drive_title(item)
        model = item.listing.info.name
        twins = sum(drive.listing.info.name == model for drive in self._drives.values())
        if twins > 1:
            # Identical models are told apart by their connections.
            label += f" [{item.listing.info.identifier}]"
        return label

    def detect(self) -> None:
        item = self._drives.get(self._selected or "")
        if item is not None:
            self._start(
                "drive",
                lambda cancel: self.service.detect(item, cancel, self.progress.emit),
                "Testing read features…",
            )

    def lookup(self) -> None:
        item = self._drives.get(self._selected or "")
        online = not bool(
            next(
                binding.read()
                for binding in self.metadata.bindings
                if binding.key == "metadata/provider/offline"
            )
        )
        if item is not None:
            self._start(
                "drive",
                lambda cancel: self.service.lookup(item, cancel, online=online),
                "Looking up read offset…",
            )

    def move_tray(self, *, opened: bool) -> None:
        item = self._drives.get(self._selected or "")
        if item is not None:
            self._start(
                "tray",
                lambda cancel: self.service.identify(item, cancel, opened=opened),
                "Opening tray…" if opened else "Closing tray…",
            )

    def pending_values(self) -> dict[str, SettingValue]:
        values = {
            binding.key: binding.read()
            for page in (self.extraction, self.encoder, self.metadata, self.filename)
            for binding in page.bindings
        }
        values["general/setup_completed"] = True
        return values

    def validateCurrentPage(self) -> bool:
        if self.busy:
            return False
        try:
            if self.currentId() == SetupPage.ENCODER:
                self.encoder.output_presets()
            if self.currentId() == SetupPage.DRIVES and self._selected:
                self._rename(self.drives.name.text())
                validate_name(self.drives.name.text())
        except ValueError as error:
            self.status.setText(str(error))
            return False
        return True

    def _page_changed(self, identifier: int) -> None:
        page = self.page(identifier)
        if isinstance(page, SetupForm):
            page.header.addWidget(self.status)
            page.header.addWidget(self.activity)
        self.status.clear()
        if identifier != SetupPage.FINISH:
            self._reviewed = None
        if identifier == SetupPage.DRIVES and not self._discovered:
            self.refresh()
        elif identifier == SetupPage.FINISH:
            try:
                profile = Profile(
                    "Current",
                    self.service.original.settings.with_changes(self.pending_values()),
                    self.service.original.drives,
                    self.encoder.output_presets(),
                )
            except ValueError as error:
                self.status.setText(str(error))
                self._controls()
                return
            drives = tuple(self._drives.values())
            self._reviewed_drives = drives
            self._candidate = profile
            self._start(
                "review",
                lambda cancel: review(profile, drives, cancel),
                "Checking output settings…",
            )
        self._controls()

    def _finished(self, result: TaskResult) -> None:
        self._controls()
        if self._operation == "save" and not result.error and not result.cancelled:
            super().accept()
            return
        if self._closing:
            super().reject()
            return
        if result.error or result.cancelled:
            self.status.setText(result.error or "Stopped")
            return
        self.status.clear()
        if self._operation == "discover":
            assert isinstance(result.value, tuple)
            present = []
            for item in result.value:
                assert isinstance(item, SetupDrive)
                key = drive_key(item.listing)
                previous = self._drives.get(key)
                if previous is not None:
                    if item.identity is None or previous.identity == item.identity:
                        item = replace(previous, listing=item.listing)
                    else:
                        item = replace(item, name=previous.name)
                self._drives[key] = item
                present.append((key, item))
            # Keep staged settings for disconnected drives; disable their actions.
            with QSignalBlocker(self.drives.selector):
                self.drives.selector.clear()
                for key, item in present:
                    self.drives.selector.addItem(self._label(item), key)
                index = self.drives.selector.findData(self._selected)
                self.drives.selector.setCurrentIndex(max(0, index))
            self.discovered_drives = tuple(item.listing for _, item in present)
            self._discovered = True
            self._select()
        elif self._operation == "drive":
            assert isinstance(result.value, SetupDrive)
            item = result.value
            self._drives[drive_key(item.listing)] = item
            self.drives.display(item)
        elif self._operation == "tray":
            self.refresh()
        elif self._operation == "review":
            assert isinstance(result.value, tuple)
            self.finish_page.display(result.value)
            self._reviewed = self._candidate
        self._controls()

    def accept(self) -> None:
        if self.busy or self.currentId() != SetupPage.FINISH or self._reviewed is None:
            return
        profile = self._with_beginner_choice(self._reviewed)
        drives = self._reviewed_drives
        self._start(
            "save",
            lambda cancel: self.service.apply(profile, drives, cancel),
            "Saving setup…",
        )

    def _with_beginner_choice(self, profile: Profile) -> Profile:
        """The reviewed profile with beginner mode as chosen on the last page.

        Turning it on sets the options beginner mode hides, as the Tools page
        does. The wizard's own output presets stay as chosen.
        """
        values: dict[str, SettingValue] = {BEGINNER_MODE: self.beginner.isChecked()}
        before = bool(self.service.original.settings.get(BEGINNER_MODE))
        self.beginner_turned_on = turned_on(before, values)
        if self.beginner_turned_on:
            values.update(BEGINNER_VALUES)
            values.update(BEGINNER_DRIVE_VALUES)
        return replace(profile, settings=profile.settings.with_changes(values))

    def reject(self) -> None:
        if self.busy:
            self._closing = True
            self.runner.cancel()
        else:
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.busy:
            self.reject()
            event.ignore()
        else:
            super().closeEvent(event)
