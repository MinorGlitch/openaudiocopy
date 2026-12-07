"""The beta notice OpenAudioCopy shows when it starts."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.preferences import Preferences

SHOW_BETA_NOTICE = "general/show_beta_notice"
ISSUES_URL = "https://github.com/MinorGlitch/openaudiocopy/issues"


class BetaNoticeDialog(QDialog):
    """Thanks the user and says the application is in beta.

    Do not show again turns the notice off for later starts once it closes.
    """

    def __init__(self, settings: Preferences, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.setWindowTitle("Welcome")

        heading = QLabel("Thank you for trying out OpenAudioCopy.")
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        message = QLabel(
            "This is a beta. Features and settings can change between versions, "
            "and some parts are still unfinished. Please report any bugs at "
            f'<a href="{ISSUES_URL}">{ISSUES_URL.removeprefix("https://")}</a>.'
        )
        message.setTextFormat(Qt.TextFormat.RichText)
        message.setOpenExternalLinks(True)
        message.setWordWrap(True)
        self.hide_notice = QCheckBox("Do not show again")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)
        layout.addWidget(heading)
        layout.addWidget(message)
        layout.addSpacing(4)
        layout.addWidget(self.hide_notice)
        layout.addWidget(buttons)

        buttons.accepted.connect(self.accept)

        self.setMinimumWidth(420)

    def done(self, result: int) -> None:
        # Closing the window counts too, so the choice is never lost.
        if self.hide_notice.isChecked():
            self.settings.update({SHOW_BETA_NOTICE: False})
        super().done(result)
