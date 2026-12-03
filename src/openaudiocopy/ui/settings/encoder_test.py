"""EAC's External Compressor Test window for a command-line encoder."""

from PySide6.QtWidgets import (
    QCheckBox,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.encoder_test import EncoderTest, run_encoder_test
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class EncoderTestDialog(TaskDialog):
    """Runs the test when opened; OK keeps the average bitrate if asked."""

    def __init__(self, preset: OutputPreset, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("External Compressor Test")
        self.resize(640, 420)
        self.result_value: EncoderTest | None = None

        self.command = QPlainTextEdit()
        self.command.setReadOnly(True)
        self.command.setMaximumHeight(80)
        self.command.setToolTip(
            "The command line passed to the external compressor. If it doesn't "
            "work out, an argument often lacks its quotes."
        )
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("Compressing a sample with sample information…")
        self.exit_code = QLabel("—")
        self.bitrate = QLabel("—")
        self.take_bitrate = QCheckBox(
            "Take over the average bitrate result to the compression options"
        )
        self.take_bitrate.setEnabled(False)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)

        form = QFormLayout()
        form.addRow("Return code :", self.exit_code)
        form.addRow("Average bitrate :", self.bitrate)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Used commandline :"))
        layout.addWidget(self.command)
        layout.addWidget(QLabel("Compressor output :"))
        layout.addWidget(self.output, 1)
        layout.addLayout(form)
        layout.addWidget(self.take_bitrate)
        layout.addWidget(self.buttons)

        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        self.runner.start(lambda cancel: run_encoder_test(preset, cancel))

    def task_finished(self, result: TaskResult) -> None:
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
        if result.cancelled:
            self.output.setPlainText("The test was cancelled.")
            return
        if result.error or not isinstance(result.value, EncoderTest):
            self.output.setPlainText(result.error or "The test did not finish.")
            return
        test = result.value
        self.result_value = test
        self.command.setPlainText(test.command_line)
        self.output.setPlainText(test.output)
        self.exit_code.setText(
            "0 – No error occured"
            if test.exit_code == 0
            else f"{test.exit_code} – the encoder reported an error"
        )
        if test.average_bitrate_kbps is None:
            self.bitrate.setText("No file was written at %dest%")
        else:
            self.bitrate.setText(f"{test.average_bitrate_kbps} kBit/s")
            self.take_bitrate.setEnabled(True)

    @property
    def chosen_bitrate(self) -> int | None:
        """The measured bitrate, when it should become the preset's."""
        if self.result_value is None or not self.take_bitrate.isChecked():
            return None
        return self.result_value.average_bitrate_kbps
