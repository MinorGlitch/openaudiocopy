"""Choose reproducible media and drive conditions without changing real devices."""

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.demo.catalog import VIRTUAL_DISCS, Scenario, album_by_key
from openaudiocopy.demo.comparison import create_examples
from openaudiocopy.ui.task_runner import TaskDialog, TaskResult


class VirtualDiscDialog(TaskDialog):
    media_change_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Virtual CD drive")
        self.setMinimumWidth(560)
        self.album = QComboBox()
        for item in VIRTUAL_DISCS:
            self.album.addItem(item.label, item.key)
        self.scenario = QComboBox()
        for scenario in Scenario:
            self.scenario.addItem(scenario.value, scenario.name)
        self.scenario.setCurrentIndex(self.scenario.findData(Scenario.CLEAN.name))
        self.description = QLabel("Test and debug the app with simulated CDs.")
        self.description.setWordWrap(True)
        self.examples = QPushButton("Create audio comparison examples…")
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Open
            | QDialogButtonBox.StandardButton.Cancel
        )

        form = QFormLayout()
        form.addRow("Disc", self.album)
        form.addRow("Condition", self.scenario)
        layout = QVBoxLayout(self)
        layout.addWidget(self.description)
        layout.addLayout(form)
        layout.addWidget(self.examples)
        self.media_controls = QGroupBox("Current virtual drive")
        media_layout = QGridLayout(self.media_controls)
        self.media_buttons: dict[str, QPushButton] = {}
        for index, (action, label) in enumerate(
            (
                ("remove", "Remove CD"),
                ("insert", "Insert CD again"),
                ("blank", "Insert blank CD-R"),
                ("dvd", "Insert DVD"),
                ("disconnect", "Disconnect drive"),
                ("reconnect", "Reconnect drive"),
            )
        ):
            button = QPushButton(label)
            button.clicked.connect(
                lambda _checked=False, action=action: self.media_change_requested.emit(
                    action
                )
            )
            self.media_buttons[action] = button
            media_layout.addWidget(button, index // 2, index % 2)
        self.media_controls.setVisible(False)
        layout.addWidget(self.media_controls)
        layout.addWidget(self.buttons)

        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.examples.clicked.connect(self.create_examples)

    def create_examples(self) -> None:
        if self.busy or self._closing:
            return
        selected = QFileDialog.getExistingDirectory(self, "Save comparison examples")
        if not selected or self._closing or not self.isVisible():
            return
        album = album_by_key(self.album.currentData())
        self.description.setText("Creating comparison examples…")
        self.runner.start(lambda cancel: create_examples(Path(selected), album, cancel))
        self._controls(False)

    def _controls(self, enabled: bool) -> None:
        self.album.setEnabled(enabled)
        self.scenario.setEnabled(enabled)
        self.examples.setEnabled(enabled)
        self.buttons.button(QDialogButtonBox.StandardButton.Open).setEnabled(enabled)

    def task_finished(self, result: TaskResult) -> None:
        if isinstance(result.value, Path):
            self.description.setText(
                f"Examples saved in {result.value}\n"
                "Use Tools → Compare WAVs to compare them. README.txt lists the pairs."
            )
        else:
            self.description.setText(result.error or "Example creation cancelled.")
        self._controls(True)
