"""Worker threads that no Qt object owns.

Qt aborts the process when a QThread is deleted while its thread still runs,
and deleting a Qt object deletes its children. A worker thread therefore has no
parent: deleting the dialog or window that started it never deletes it. It
keeps itself alive until its thread has ended, then deletes itself.
"""

from typing import ClassVar

from PySide6.QtCore import Qt, QThread, Slot


class WorkerThread(QThread):
    # Running threads, so Python keeps them alive without an owner.
    _running: ClassVar[set[WorkerThread]] = set()

    def __init__(self) -> None:
        super().__init__(None)

        # finished is emitted from the thread itself just before it ends; the
        # queued slot runs in the thread that created this object.
        self.finished.connect(self._ended, Qt.ConnectionType.QueuedConnection)

    def start(
        self, priority: QThread.Priority = QThread.Priority.InheritPriority
    ) -> None:
        WorkerThread._running.add(self)
        super().start(priority)

    @Slot()
    def _ended(self) -> None:
        self.wait()
        WorkerThread._running.discard(self)
        self.deleteLater()
