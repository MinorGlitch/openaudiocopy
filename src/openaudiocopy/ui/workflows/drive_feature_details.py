"""Secondary detection diagnostics and staged per-drive overrides."""

from dataclasses import replace

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.devices.hardware.detection.model import (
    DriveOptions,
    DriveRecord,
    Outcome,
)
from openaudiocopy.devices.hardware.detection.strategy import (
    chosen_options,
    detected_features,
    select_strategy,
)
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
        # EAC's three feature boxes. Detection fills in the first two; using
        # C2 is offered where the drive returns the pointers and is off until
        # chosen, because detection does not show that they mark every error.
        declared = drive.declared_features
        detected_stream, detected_cache = detected_features(record, declared=declared)
        options = record.options
        self.stream = QCheckBox("Drive has 'Accurate Stream' feature")
        self.stream.setChecked(
            detected_stream
            if options.accurate_stream is None
            else options.accurate_stream
        )
        self.cache = QCheckBox("Drive caches audio data")
        self.cache.setChecked(
            detected_cache if options.caches_audio is None else options.caches_audio
        )
        self.c2 = QCheckBox("Drive is capable of retrieving C2 error information")
        c2_returned = record.detection.c2_support.outcome == Outcome.YES or (
            declared is not None and declared.use_c2
        )
        self.c2.setEnabled(c2_returned)
        self.c2.setChecked(options.use_c2 and c2_returned)
        self.c2.setToolTip(
            "One read without C2 errors delivers a block; without this, two "
            "matching reads do. Faster, but a drive that misses errors then "
            "delivers them unnoticed."
        )
        self.assumptions = QLabel()
        self.assumptions.setWordWrap(True)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        explanation = QLabel(
            "The boxes show what detection found. A change is applied only "
            "when you choose Apply in the detection window."
        )
        explanation.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(drive.info.name))
        layout.addWidget(self.results, 1)
        layout.addWidget(explanation)
        for control in (self.stream, self.cache, self.c2):
            layout.addWidget(control)
        layout.addWidget(self.assumptions)
        layout.addWidget(self.buttons)

        for control in (self.stream, self.cache, self.c2):
            control.toggled.connect(self._controls)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self._controls()

    def options(self) -> DriveOptions:
        return chosen_options(
            self.record,
            accurate_stream=self.stream.isChecked(),
            caches_audio=self.cache.isChecked(),
            use_c2=self.c2.isChecked(),
            declared=self.drive.declared_features,
        )

    def _controls(self) -> None:
        strategy = select_strategy(
            replace(self.record, options=self.options()),
            declared=self.drive.declared_features,
        )
        self.assumptions.setText(
            "\n".join(strategy.notes) or "Reading uses the detected results."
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
        if result.overread is not None:
            lines.append(
                f"Overread Lead-In/Out: {result.overread.outcome.value}. "
                f"{result.overread.reason}"
            )
        if result.lead_out_method is not None:
            lines.append(
                f"The lead-out was read with Read command "
                f"{result.lead_out_method.label}, which rips use while vendor "
                "read commands are allowed."
            )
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
