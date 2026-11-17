"""Background drive discovery and media loading through the hardware service."""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.devices.hardware import HardwareService
from openaudiocopy.devices.hardware.detection.store import CapabilityStore
from openaudiocopy.devices.hardware.detection.strategy import configure
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.devices.hardware.interfaces import DeviceListing
from openaudiocopy.devices.hardware.probe import CacheProbeReport, observe_cache
from openaudiocopy.devices.names import DriveNames
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult

from .drive_features import DriveFeaturesDialog


class HardwareDialog(TaskDialog):
    @property
    def discovered_drives(self) -> tuple[DeviceListing, ...]:
        return self._devices

    @property
    def busy(self) -> bool:
        return self.runner.busy or (
            self.features_dialog is not None and self.features_dialog.busy
        )

    def reject(self) -> None:
        if self.features_dialog is not None and self.features_dialog.busy:
            self._closing = True
            self.features_dialog.reject()
            return
        super().reject()

    def _features_finished(self) -> None:
        if self._closing:
            self.reject()
        else:
            self._controls(True)

    def __init__(
        self,
        hardware: HardwareService,
        parent: QWidget | None = None,
        *,
        store: CapabilityStore | None = None,
        names: DriveNames | None = None,
        restore_speed: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.hardware = hardware
        self.store = store
        self.names = names
        self.restore_speed = restore_speed
        self.features_dialog: DriveFeaturesDialog | None = None
        self.selected_drive: HardwareDrive | None = None
        self._devices: tuple[DeviceListing, ...] = ()
        self._operation = "discover"
        self._dismissed = False

        self.setWindowTitle("Load audio CD")
        self.setMinimumWidth(460)
        self.selector = QComboBox()
        self.selector.setAccessibleName("Available optical drives")
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(self.fontMetrics().lineSpacing() * 3)
        self.refresh_button = QPushButton("Refresh drives")
        self.load_button = QPushButton("Load CD")
        self.probe_button = QPushButton("Inspect read behavior")
        self.features_button = QPushButton("Drive features…")
        self.features_button.setToolTip(
            "Detect caching, accurate-stream behavior and C2 support."
        )
        self.options_button = QPushButton("Drive options…")
        self.options_button.setCheckable(True)
        self.options_button.setAutoDefault(False)
        self.options = QWidget()
        options_layout = QVBoxLayout(self.options)
        options_layout.setContentsMargins(0, 0, 0, 0)
        options_layout.addWidget(self.features_button)
        options_layout.addWidget(self.probe_button)
        self.options.hide()
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.buttons.addButton(
            self.refresh_button, QDialogButtonBox.ButtonRole.ActionRole
        )
        self.buttons.addButton(self.load_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.buttons.addButton(
            self.options_button, QDialogButtonBox.ButtonRole.ActionRole
        )

        layout = QVBoxLayout(self)
        layout.addWidget(self.selector)
        layout.addWidget(self.status)
        layout.addWidget(self.options)
        layout.addWidget(self.buttons)

        self.refresh_button.clicked.connect(self.refresh)
        self.load_button.clicked.connect(self.load_selected)
        self.probe_button.clicked.connect(self.inspect_selected)
        self.features_button.clicked.connect(self.features_selected)
        self.options_button.toggled.connect(self._show_options)
        self.buttons.rejected.connect(self.reject)
        self.selector.currentIndexChanged.connect(self._selection_changed)
        self._controls(False)
        QTimer.singleShot(0, self, self.refresh)

    def done(self, result: int) -> None:
        if self.busy:
            self.reject()
            return
        self._dismissed = True
        super().done(result)

    def _show_options(self, visible: bool) -> None:
        self.options.setVisible(visible)
        self.options_button.setText("Hide options" if visible else "Drive options…")
        self.adjustSize()

    def _controls(self, enabled: bool) -> None:
        self.selector.setEnabled(enabled and bool(self._devices))
        self.refresh_button.setEnabled(enabled)
        self.options_button.setEnabled(enabled)
        index = self.selector.currentIndex()
        self.load_button.setEnabled(
            enabled
            and 0 <= index < len(self._devices)
            and self._devices[index].media_present
        )
        self.probe_button.setEnabled(self.load_button.isEnabled())
        self.features_button.setEnabled(
            self.load_button.isEnabled() and self.store is not None
        )

    def features_selected(self) -> None:
        index = self.selector.currentIndex()
        if self.busy or not 0 <= index < len(self._devices) or self.store is None:
            return
        identifier = self._devices[index].info.identifier
        self._operation = "features"
        self._controls(False)
        self.runner.start(lambda cancel: self.hardware.load(identifier, cancel))

    def inspect_selected(self) -> None:
        index = self.selector.currentIndex()
        if self.busy or not 0 <= index < len(self._devices):
            return
        identifier = self._devices[index].info.identifier
        self._operation = "inspect"
        self.status.setText(
            "Measuring repeated reads and a bounded displacement window…"
        )
        self._controls(False)

        def inspect(cancel: CancellationToken) -> CacheProbeReport:
            drive = self.hardware.load(identifier, cancel)
            return observe_cache(drive, cancel)

        self.runner.start(inspect)

    def refresh(self) -> None:
        if self.busy or self._closing or self._dismissed:
            return

        self._operation = "discover"
        self.status.setText("Looking for optical drives…")
        self._controls(False)
        self.runner.start(self.hardware.discover)

    def load_selected(self) -> None:
        index = self.selector.currentIndex()
        if self.busy or not 0 <= index < len(self._devices):
            return

        identifier = self._devices[index].info.identifier
        self._operation = "load"
        self.status.setText("Reading the disc table of contents…")
        self._controls(False)

        def load(cancel: CancellationToken) -> HardwareDrive:
            drive = self.hardware.load(identifier, cancel)
            record = self.store.load(drive.identity) if self.store is not None else None
            return configure(drive, record) if record is not None else drive

        self.runner.start(load)

    def _selection_changed(self) -> None:
        index = self.selector.currentIndex()
        if not 0 <= index < len(self._devices):
            return

        device = self._devices[index]
        if device.unavailable_reason:
            self.status.setText(device.unavailable_reason)
        elif not device.media_present:
            self.status.setText("No CD detected. Insert a disc, then refresh.")
        else:
            self.status.setText("CD detected.")

        self._controls(not self.busy)

    def task_finished(self, result: TaskResult) -> None:
        self._controls(True)
        if result.error or result.cancelled:
            self.status.setText(result.error or "Cancelled")
            return

        if self._operation == "load":
            if not isinstance(result.value, HardwareDrive):
                raise TypeError("Hardware service returned an invalid drive")

            self.selected_drive = result.value
            self.accept()
            return

        if self._operation == "inspect":
            if not isinstance(result.value, CacheProbeReport):
                raise TypeError("Hardware probe returned an invalid report")
            self.status.setText(result.value.summary)
            return

        if self._operation == "features":
            if not isinstance(result.value, HardwareDrive) or self.store is None:
                raise TypeError("Invalid drive feature setup")
            self.features_dialog = DriveFeaturesDialog(
                result.value,
                self.store,
                self,
                restore_speed=self.restore_speed,
            )
            self.features_dialog.finished.connect(self._features_finished)
            self.features_dialog.accepted.connect(
                lambda: self.status.setText(
                    "Saved drive settings will apply when you load the CD."
                )
            )
            self.features_dialog.open()
            return

        if not isinstance(result.value, tuple) or not all(
            isinstance(device, DeviceListing) for device in result.value
        ):
            raise TypeError("Hardware service returned invalid discovery data")

        self._devices = result.value
        self.selector.clear()
        for device in self._devices:
            self.selector.addItem(
                self.names.label(device) if self.names else device.info.name
            )

        if self._devices:
            self._selection_changed()
        else:
            self.status.setText(
                "No optical drives found. Connect a drive, then refresh."
            )
        self._controls(True)
