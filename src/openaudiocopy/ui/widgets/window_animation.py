"""Update animated widgets on their window's display refresh requests."""

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtGui import QWindow
from PySide6.QtWidgets import QWidget


class WindowAnimation(QObject):
    """Call a synchronous, limited repaint on each requested display refresh."""

    def __init__(self, widget: QWidget, paint: Callable[[], None]) -> None:
        super().__init__(widget)
        self._widget = widget
        self._paint = paint
        self._window: QWindow | None = None
        self._requested = False
        self.running = False

        # Request the next frame after Qt has finished handling the current one.
        # This timer only defers that request; it does not set the animation rate.
        self._next_frame = QTimer(self)
        self._next_frame.setSingleShot(True)
        self._next_frame.timeout.connect(self._request_frame)
        widget.installEventFilter(self)

    def start(self) -> None:
        if self.running:
            return

        self.running = True
        self._bind_window()
        self._request_frame()

    def stop(self) -> None:
        self.running = False
        self._next_frame.stop()

    def _bind_window(self) -> None:
        window = self._widget.window().windowHandle()
        if window is self._window:
            return

        if self._window is not None:
            self._window.removeEventFilter(self)
            self._window.destroyed.disconnect(self._window_destroyed)
        self._window = window
        self._requested = False
        if window is not None:
            window.installEventFilter(self)
            window.destroyed.connect(self._window_destroyed)

    def _window_destroyed(self) -> None:
        self._window = None
        self._requested = False
        self._next_frame.stop()

    def _request_frame(self) -> None:
        if (
            self.running
            and not self._requested
            and self._widget.isVisible()
            and self._window is not None
            and self._window.isExposed()
        ):
            self._requested = True
            self._window.requestUpdate()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._widget and event.type() == QEvent.Type.Show:
            self._bind_window()
            if self.running:
                self._next_frame.start(0)
        elif watched is self._window:
            if event.type() == QEvent.Type.Expose and self.running:
                self._next_frame.start(0)
            elif event.type() == QEvent.Type.UpdateRequest and self._requested:
                self._requested = False
                if self.running and self._widget.isVisible():
                    self._paint()
                    self._next_frame.start(0)
                # This request belongs to the animation, whose callback painted
                # its changed regions. The default QWidget window handler would
                # repaint the entire window again, including unrelated controls.
                return True

        # Leave ordinary widget updates and other window requests to Qt.
        return False
