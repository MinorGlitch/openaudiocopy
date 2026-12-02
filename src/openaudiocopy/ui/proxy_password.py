"""Ask for the proxy password once per session, from whichever thread needs it.

Web requests run in worker threads. The prompt opens on the GUI thread while
the requesting worker waits, still able to cancel. The dialog follows EAC's
Proxy Authentification prompt, with Cancel added.
"""

from collections.abc import Callable
from threading import Event, Lock

from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.proxy import ProxyServer


class ProxyPasswordDialog(QDialog):
    def __init__(self, server: ProxyServer, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.setWindowTitle("Proxy Authentication")

        message = QLabel("Please enter your proxy password")
        server_label = QLabel(f"{server.username} at {server.host}:{server.port}")
        server_label.setWordWrap(True)
        self.password = QLineEdit()
        self.password.setObjectName("proxy_password")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        form = QFormLayout()
        form.addRow("Proxy password:", self.password)
        layout = QVBoxLayout(self)
        layout.addWidget(message)
        layout.addWidget(server_label)
        layout.addLayout(form)
        layout.addWidget(buttons)

        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        self.password.setFocus()


class _PendingPrompt:
    def __init__(self, server: ProxyServer) -> None:
        self.server = server
        self.answered = Event()
        self.password: str | None = None
        self._lock = Lock()

    def answer(self, password: str | None) -> None:
        with self._lock:
            if not self.answered.is_set():
                self.password = password
                self.answered.set()


class ProxyPasswordPrompt(QObject):
    """A ProxyRoute prompt that shows ProxyPasswordDialog on the GUI thread."""

    _requested = Signal(object)
    _abandoned = Signal(object)

    def __init__(self, show: Callable[[QDialog], None], parent: QWidget) -> None:
        super().__init__(parent)

        self._show = show
        self._parent = parent
        self.dialog: ProxyPasswordDialog | None = None
        self._pending: _PendingPrompt | None = None

        self._requested.connect(self._open)
        self._abandoned.connect(self._close)

    def __call__(self, server: ProxyServer, cancel: CancellationToken) -> str | None:
        if QThread.currentThread() is self.thread():
            dialog = ProxyPasswordDialog(server, self._parent)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            password = dialog.password.text() if accepted else None
            dialog.deleteLater()
            return password

        pending = _PendingPrompt(server)
        self._requested.emit(pending)

        while not pending.answered.wait(0.05):
            if cancel.cancelled:
                pending.answer(None)
                self._abandoned.emit(pending)
                cancel.check()

        return pending.password

    @Slot(object)
    def _open(self, pending: _PendingPrompt) -> None:
        if pending.answered.is_set():
            return

        dialog = ProxyPasswordDialog(pending.server, self._parent)
        dialog.accepted.connect(lambda: pending.answer(dialog.password.text()))
        dialog.finished.connect(lambda: pending.answer(None))
        # Closing the main window deletes the dialog without finishing it.
        dialog.destroyed.connect(lambda: pending.answer(None))
        dialog.finished.connect(lambda: self._closed(dialog))
        self.dialog = dialog
        self._pending = pending
        self._show(dialog)

    @Slot(object)
    def _close(self, pending: _PendingPrompt) -> None:
        if self._pending is pending and self.dialog is not None:
            self.dialog.reject()

    def _closed(self, dialog: ProxyPasswordDialog) -> None:
        if self.dialog is dialog:
            self.dialog = None
            self._pending = None
