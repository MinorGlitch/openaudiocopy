"""Status, suspicious-position and AccurateRip result presentation."""

from pathlib import Path

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.ui.availability import PREVIEW_ONLY, mark_unimplemented

from .state import TrackResult, result_text


class AccurateRipResultsDialog(QDialog):
    def __init__(
        self,
        results: tuple[TrackResult, ...],
        parent: QWidget | None = None,
        *,
        demo: bool = True,
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("AccurateRip Results")
        self.resize(540, 450)

        layout = QVBoxLayout(self)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        text = "AccurateRip verification\n\n"

        if demo:
            text += (
                "UI preview. No database lookup or checksum comparison "
                "has been performed.\n\n"
            )

        text += "\n".join(
            f"Track {item.number:02d}: {item.verification}" for item in results
        )
        self.report.setPlainText(text)
        layout.addWidget(self.report)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


class PossibleErrorsDialog(QDialog):
    def __init__(
        self, results: tuple[TrackResult, ...], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Possible Errors")
        self.resize(480, 450)

        layout = QVBoxLayout(self)
        label = QLabel("Please select track or range of suspicious positions")
        label.setWordWrap(True)
        layout.addWidget(label)

        self.positions = QTreeWidget()
        self.positions.setHeaderHidden(True)

        for result in results:
            if result.suspicious_positions:
                track = QTreeWidgetItem([f"Track {result.number:02d}: {result.title}"])

                for position in result.suspicious_positions:
                    track.addChild(QTreeWidgetItem([position]))

                self.positions.addTopLevelItem(track)

        self.positions.expandAll()
        layout.addWidget(self.positions)
        layout.addWidget(QLabel("Actual position : —"))

        buttons = QHBoxLayout()

        for text in ("Play", "Stop", "Glitch Removal"):
            button = QPushButton(text)
            button.setEnabled(False)
            button.setToolTip("Audio processing is not connected yet.")
            mark_unimplemented(button, "Not implemented: audio playback and repair.")
            buttons.addWidget(button)

        close = QPushButton("OK")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)


class ResultsDialog(QDialog):
    def __init__(
        self,
        results: tuple[TrackResult, ...],
        parent: QWidget | None = None,
        *,
        demo: bool = True,
    ) -> None:
        super().__init__(parent)

        self.setWindowTitle("Status and Error Messages")
        self.resize(740, 470)
        self.results = results
        self.demo = demo

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Track status and errors"))

        self.report = QPlainTextEdit(result_text(results, demo=demo))
        self.report.setReadOnly(True)
        layout.addWidget(self.report)

        buttons = QHBoxLayout()
        self.errors_button = QPushButton("Possible Errors")
        self.errors_button.setEnabled(
            any(item.suspicious_positions for item in results)
        )
        self.errors_button.clicked.connect(self.show_errors)

        self.log_button = QPushButton("Create Log")
        self.log_button.clicked.connect(self.choose_log_file)

        self.accuraterip_button = QPushButton("AccurateRip Results")
        mark_unimplemented(self.accuraterip_button, PREVIEW_ONLY)
        self.accuraterip_button.clicked.connect(self.show_verification)

        self.ok_button = QPushButton("OK")
        self.ok_button.clicked.connect(self.accept)
        buttons.addWidget(self.errors_button)
        buttons.addWidget(self.log_button)
        buttons.addWidget(self.accuraterip_button)
        buttons.addStretch()
        buttons.addWidget(self.ok_button)
        layout.addLayout(buttons)

    def show_errors(self) -> None:
        PossibleErrorsDialog(self.results, self).exec()

    def show_verification(self) -> None:
        AccurateRipResultsDialog(self.results, self, demo=self.demo).exec()

    def save_log(self, path: Path) -> None:
        path.write_text(self.report.toPlainText(), encoding="utf-8")

    def choose_log_file(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Create Log",
            "openaudiocopy-ui-preview.log",
            "Log files (*.log);;Text files (*.txt)",
        )
        if not filename:
            return

        try:
            self.save_log(Path(filename))
        except OSError as error:
            QMessageBox.warning(self, "Create Log", f"Could not save the log:\n{error}")
