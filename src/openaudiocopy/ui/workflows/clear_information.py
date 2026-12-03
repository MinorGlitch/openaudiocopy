"""Clear Actual CD Information: EAC's confirmation with a base name."""

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)


class ClearInformationDialog(QDialog):
    def __init__(self, base_name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.setWindowTitle("Clear")
        self.setMinimumWidth(340)

        warning = QLabel("All data of the actual CD will be deleted!")
        warning.setWordWrap(True)
        self.base_name = QLineEdit(base_name)
        self.base_name.setAccessibleName("Base name")
        self.base_name.setToolTip(
            'Track titles become the base name and their number, e.g. "Track 01".'
        )
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        form = QFormLayout()
        form.addRow("Base name :", self.base_name)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Clear actual CD information"))
        layout.addWidget(warning)
        layout.addLayout(form)
        layout.addWidget(self.buttons)

        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.base_name.textChanged.connect(self._update)
        self._update()

    def _update(self) -> None:
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        assert ok is not None
        ok.setEnabled(bool(self.base_name.text().strip()))
