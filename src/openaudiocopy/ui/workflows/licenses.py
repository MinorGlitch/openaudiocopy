"""Offline reader for application and third-party licenses."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.notices import available_notices


class LicensesDialog(QDialog):
    def __init__(self, parent: QWidget, *, third_party: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle(
            "Third-party notices" if third_party else "OpenAudioCopy license"
        )
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMinimumSize(480, 360)
        self.resize(740, min(680, self.screen().availableGeometry().height() - 100))

        self._notices = available_notices(third_party=third_party)
        self.selector = QComboBox()
        self.selector.setAccessibleName("License")
        self.selector.setMinimumContentsLength(32)
        self.selector.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.selector.addItems([notice.title for notice in self._notices])
        self.selector.setVisible(third_party)

        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setAccessibleName("License text")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)

        layout = QVBoxLayout(self)
        layout.addWidget(self.selector)
        layout.addWidget(self.text, 1)
        layout.addWidget(buttons)

        self.selector.currentIndexChanged.connect(self._select)
        buttons.rejected.connect(self.reject)
        self._select(0)

    def _select(self, index: int) -> None:
        self.text.setPlainText(self._notices[index].text)
