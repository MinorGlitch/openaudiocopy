"""GD3 sign-in for this session; it never enters profiles or the library."""

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.external.gd3.soap import GD3Credentials


class GD3Login(QDialog):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        username: str = "",
        notice: str = "",
    ) -> None:
        super().__init__(parent)

        self.credentials: GD3Credentials | None = None
        self.setWindowTitle("Sign in to GD3")
        # Wide enough for the title and the wrapped notice, which a narrow
        # dialog cuts off.
        self.setMinimumWidth(400)
        self.username = QLineEdit(username)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.notice = QLabel(
            notice
            or "Use your GD3 web-service account. Kept until you quit; "
            "save it in GD3 Options to sign in automatically."
        )
        self.notice.setWordWrap(True)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        layout = QVBoxLayout(self)
        layout.addWidget(self.notice)
        form = QFormLayout()
        form.addRow("Username:", self.username)
        form.addRow("Password:", self.password)
        layout.addLayout(form)
        layout.addWidget(self.buttons)

        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    def accept(self) -> None:
        try:
            self.credentials = GD3Credentials(
                self.username.text(), self.password.text()
            )
        except ValueError as error:
            self.notice.setText(str(error))
            return
        self.password.clear()
        super().accept()

    def reject(self) -> None:
        self.password.clear()
        super().reject()
