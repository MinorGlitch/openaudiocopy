"""Show what a CTDB submission sends, and send it only when the user agrees.

The rip runs in a worker thread. The window opens on the GUI thread while the
worker waits, still able to cancel, as the proxy password prompt does.
"""

from collections.abc import Callable
from threading import Event, Lock

from PySide6.QtCore import QObject, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from openaudiocopy.application.ctdb_submission import SubmissionPreview
from openaudiocopy.core.control import CancellationToken

# Long values, such as the syndromes, are cut short in the list; the tooltip
# shows them whole.
SHOWN_CHARACTERS = 72

# What each field of the CUETools client's form carries.
MEANINGS = {
    "parityfile": "A recovery file follows",
    "parity": "Disc checksums in CTDB's older format",
    "syndrome": "Disc checksums used to match entries",
    "confirmid": "The entry this rip confirms",
    "ctdb": "Protocol version",
    "npar": "Number of checksums per position",
    "maxid": "Newest entry the lookup found",
    "toc": "Track start positions and lead-out",
    "crc32": "Whole-disc CRC",
    "trackcrcs": "Track CRCs",
    "confidence": "Confidence the entry gains",
    "userid": "Hash of this computer's name and system ID",
    "quality": "Read quality, 0 to 100",
    "drivename": "Drive model",
    "barcode": "Barcode",
    "artist": "Album artist",
    "title": "Album title",
}


class CTDBSubmissionDialog(QDialog):
    def __init__(
        self, preview: SubmissionPreview, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Submit to CUETools DB")
        self.resize(860, 480)

        intro = QLabel(
            "OpenAudioCopy will send these fields to the CUETools database at "
            "db.cue.tools."
        )
        intro.setWordWrap(True)
        self.fields = QTreeWidget()
        self.fields.setObjectName("ctdb_submission_fields")
        self.fields.setHeaderLabels(("Field", "Meaning", "Value"))
        self.fields.setRootIsDecorated(len(preview.forms) > 1)
        header = self.fields.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        for number, form in enumerate(preview.forms, 1):
            parent_item = self._form_item(number, form, len(preview.forms))
            for name, value in form:
                shown = value
                if len(value) > SHOWN_CHARACTERS:
                    shown = value[:SHOWN_CHARACTERS] + "…"
                item = QTreeWidgetItem((name, MEANINGS.get(name, ""), shown))
                item.setToolTip(2, value)
                if parent_item is None:
                    self.fields.addTopLevelItem(item)
                else:
                    parent_item.addChild(item)
        self.fields.expandAll()
        recovery = QLabel(
            "CUETools DB may then ask for a recovery file of up to "
            f"{round(preview.recovery_bytes / 1024)} KB. The file contains "
            "checksums only."
        )
        recovery.setWordWrap(True)
        buttons = QDialogButtonBox()
        self.send = buttons.addButton("Send", QDialogButtonBox.ButtonRole.AcceptRole)
        self.dont_send = buttons.addButton(
            "Don't Send", QDialogButtonBox.ButtonRole.RejectRole
        )
        self.send.setDefault(True)

        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.fields, 1)
        layout.addWidget(recovery)
        layout.addWidget(buttons)

        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

    def _form_item(
        self, number: int, form: tuple[tuple[str, str], ...], count: int
    ) -> QTreeWidgetItem | None:
        if count == 1:
            return None
        confirm = dict(form).get("confirmid")
        title = f"Confirm entry {confirm}" if confirm else "New entry"
        item = QTreeWidgetItem((f"{number}. {title}", "", ""))
        self.fields.addTopLevelItem(item)
        return item


class _PendingReview:
    def __init__(self, preview: SubmissionPreview) -> None:
        self.preview = preview
        self.answered = Event()
        self.send = False
        self._lock = Lock()

    def answer(self, send: bool) -> None:
        with self._lock:
            if not self.answered.is_set():
                self.send = send
                self.answered.set()


class CTDBSubmissionReview(QObject):
    """A SubmissionReview that asks with CTDBSubmissionDialog on the GUI thread."""

    _requested = Signal(object)
    _abandoned = Signal(object)

    def __init__(self, show: Callable[[QDialog], None], parent: QWidget) -> None:
        super().__init__(parent)

        self._show = show
        self._parent = parent
        self.dialog: CTDBSubmissionDialog | None = None
        self._pending: _PendingReview | None = None

        self._requested.connect(self._open)
        self._abandoned.connect(self._close)

    def __call__(self, preview: SubmissionPreview, cancel: CancellationToken) -> bool:
        if QThread.currentThread() is self.thread():
            dialog = CTDBSubmissionDialog(preview, self._parent)
            send = dialog.exec() == QDialog.DialogCode.Accepted
            dialog.deleteLater()
            return send

        pending = _PendingReview(preview)
        self._requested.emit(pending)
        while not pending.answered.wait(0.05):
            if cancel.cancelled:
                pending.answer(False)
                self._abandoned.emit(pending)
                cancel.check()
        return pending.send

    @Slot(object)
    def _open(self, pending: _PendingReview) -> None:
        if pending.answered.is_set():
            return

        dialog = CTDBSubmissionDialog(pending.preview, self._parent)
        dialog.accepted.connect(lambda: pending.answer(True))
        dialog.finished.connect(lambda: pending.answer(False))
        # Closing the main window deletes the dialog without finishing it.
        dialog.destroyed.connect(lambda: pending.answer(False))
        dialog.finished.connect(lambda: self._closed(dialog))
        self.dialog = dialog
        self._pending = pending
        self._show(dialog)

    @Slot(object)
    def _close(self, pending: _PendingReview) -> None:
        if self._pending is pending and self.dialog is not None:
            self.dialog.reject()

    def _closed(self, dialog: CTDBSubmissionDialog) -> None:
        if self.dialog is dialog:
            self.dialog = None
            self._pending = None
