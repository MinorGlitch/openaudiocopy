"""Deliver terminal shutdown requests through the normal Qt close sequence."""

import signal
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from types import FrameType

from PySide6.QtCore import QTimer


@contextmanager
def shutdown_on_signals(close: Callable[[], object]) -> Iterator[None]:
    pending = False
    timer = QTimer()
    timer.setInterval(100)

    def received(_number: int, _frame: FrameType | None) -> None:
        nonlocal pending
        # A Python signal can arrive inside another callback or a lock. Do not
        # call Qt or interrupt worker cleanup from this handler.
        pending = True

    def dispatch() -> None:
        nonlocal pending
        if not pending:
            return

        # Close may enter a nested event loop for an unsaved-document prompt.
        # Coalesce interrupts until it returns instead of reentering shutdown.
        timer.stop()
        try:
            close()
        finally:
            pending = False
            timer.start()

    timer.timeout.connect(dispatch)
    with ExitStack() as cleanup:
        for number in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(number, received)
            cleanup.callback(signal.signal, number, previous)

        # This also gives Python regular execution time while Qt is otherwise
        # idle, so a terminal signal does not need a mouse or keyboard event.
        timer.start()
        cleanup.callback(timer.timeout.disconnect, dispatch)
        cleanup.callback(timer.stop)
        yield
