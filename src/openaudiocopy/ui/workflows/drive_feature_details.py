"""Secondary detection diagnostics and staged per-drive overrides."""

from dataclasses import replace

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.devices.hardware.detection.model import (
    CacheChoice,
    Choice,
    DriveOptions,
    DriveRecord,
    Outcome,
)
from openaudiocopy.devices.hardware.detection.strategy import select_strategy
from openaudiocopy.devices.hardware.drive import HardwareDrive
from openaudiocopy.ui.drive_speeds import speed_label, speed_multiple


class DriveFeatureDetailsDialog(QDialog):
    def __init__(
        self, drive: HardwareDrive, record: DriveRecord, parent: QWidget
    ) -> None:
        super().__init__(parent)
        self.drive = drive
        self.record = record
        self.setWindowTitle("Drive Feature Details")
        self.resize(610, 560)

        self.results = QPlainTextEdit()
        self.results.setReadOnly(True)
        self.results.setPlainText(self._report())
        self.results.setMinimumHeight(180)
        self.cache = QComboBox()
        for label, value in (
            ("Automatic", "auto"),
            ("Assume no caching", "uncached"),
            ("Use displacement settings", "displace"),
        ):
            self.cache.addItem(label, value)
        self.eviction = QSpinBox()
        self.eviction.setRange(1, 8192)
        self.ahead = QSpinBox()
        self.ahead.setRange(0, 8192)
        self.stream = self._choice()
        # The user's choice, as in EAC. Detection shows only that the drive
        # returns the pointers, so it is offered where they arrive.
        self.c2 = QCheckBox("Use C2 error information")
        c2_returned = record.detection.c2_support.outcome == Outcome.YES or (
            drive.declared_features is not None and drive.declared_features.use_c2
        )
        self.c2.setEnabled(c2_returned)
        self.c2.setToolTip(
            "One read without C2 errors delivers a block; without this, two "
            "matching reads do. Faster, but a drive that misses errors then "
            "delivers them unnoticed."
        )
        self.assumptions = QLabel()
        self.assumptions.setWordWrap(True)
        options = record.options
        self.cache.setCurrentIndex(self.cache.findData(options.cache.value))
        self.eviction.setValue(options.eviction_sectors)
        self.ahead.setValue(options.read_ahead_sectors)
        self.stream.setCurrentIndex(self.stream.findData(options.accurate_stream.value))
        self.c2.setChecked(options.use_c2 and c2_returned)

        form = QFormLayout()
        form.addRow("Cache handling", self.cache)
        form.addRow("Displacement sectors", self.eviction)
        form.addRow("Read-ahead margin", self.ahead)
        form.addRow("Accurate Stream", self.stream)
        form.addRow(self.c2)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        explanation = QLabel(
            "Manual choices override automatic settings. They are applied only "
            "when you choose Apply in the detection window."
        )
        explanation.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(drive.info.name))
        layout.addWidget(self.results, 1)
        layout.addWidget(explanation)
        layout.addLayout(form)
        layout.addWidget(self.assumptions)
        layout.addWidget(self.buttons)

        for control in (self.cache, self.stream):
            control.currentIndexChanged.connect(self._controls)
        self.c2.toggled.connect(self._controls)
        self.eviction.valueChanged.connect(self._controls)
        self.ahead.valueChanged.connect(self._controls)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self._controls()

    @staticmethod
    def _choice() -> QComboBox:
        control = QComboBox()
        for label, value in (
            ("Automatic", "auto"),
            ("Assume enabled", "on"),
            ("Disabled", "off"),
        ):
            control.addItem(label, value)
        return control

    def options(self) -> DriveOptions:
        return DriveOptions(
            cache=CacheChoice(self.cache.currentData()),
            eviction_sectors=self.eviction.value(),
            read_ahead_sectors=self.ahead.value(),
            accurate_stream=Choice(self.stream.currentData()),
            use_c2=self.c2.isChecked(),
        )

    def _controls(self) -> None:
        self.eviction.setEnabled(self.cache.currentData() == "displace")
        self.ahead.setEnabled(self.eviction.isEnabled())
        strategy = select_strategy(
            replace(self.record, options=self.options()),
            declared=self.drive.declared_features,
        )
        self.assumptions.setText(
            "\n".join(strategy.notes) or "Automatic settings use the detected results."
        )

    def _report(self) -> str:
        result = self.record.detection
        lines = [f"Measured: {result.completed_at}"]
        for label, finding in (
            ("Caching", result.cache.caching),
            ("Accurate Stream", result.accurate_stream),
            ("C2 Error Info", result.c2_support),
        ):
            lines.append(f"{label}: {finding.outcome.value}. {finding.reason}")
        rule = result.cache.rule
        if rule is not None:
            lines.append(
                f"Measured cache handling: {rule.eviction_sectors} "
                f"displacement sectors; {rule.read_ahead_sectors} "
                "read-ahead margin."
            )
        lines.append(self._speed_report())
        return "\n\n".join(lines)

    def _speed_report(self) -> str:
        speeds = self.record.detection.selectable_speeds
        if speeds is None:
            return (
                "Read speeds: not determined. "
                "The drive's speed could not be set or read back."
            )
        if not speeds.rates:
            return "Read speeds: the drive confirmed none of the requested speeds."

        text = "Read speeds: " + ", ".join(speed_label(rate) for rate in speeds.rates)
        text += (
            f". Slower requests are answered with {speed_multiple(speeds.rates[0])}."
        )
        if speeds.detail:
            text += f" The list may be incomplete: {speeds.detail}."
        return text
