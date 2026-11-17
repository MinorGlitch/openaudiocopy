"""Keep the latest worker progress without filling the UI event queue."""

from collections.abc import Callable
from threading import Lock

from PySide6.QtCore import QObject, QTimer


class WorkerProgress(QObject):
    def __init__(
        self, parent: QObject, update: Callable[[str, int, int], None]
    ) -> None:
        super().__init__(parent)
        self._lock = Lock()
        self._latest: tuple[str, int, int] | None = None
        self._update = update
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self.flush)

    def start(self) -> None:
        with self._lock:
            self._latest = None
        self._timer.start()

    def report(self, stage: str, done: int, total: int) -> None:
        # Called by the worker. No Qt calls and no widget access here.
        with self._lock:
            self._latest = (stage, done, total)

    def flush(self) -> None:
        with self._lock:
            latest, self._latest = self._latest, None
        if latest is not None:
            self._update(*latest)

    def stop(self) -> None:
        self._timer.stop()
        with self._lock:
            self._latest = None
