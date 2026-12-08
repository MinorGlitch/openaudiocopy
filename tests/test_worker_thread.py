"""Worker threads outlive whatever started them, and end on their own."""

from threading import Event

from PySide6.QtCore import QCoreApplication, QEvent, QObject
from pytestqt.qtbot import QtBot

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.ui.task_runner import TaskResult, TaskRunner
from openaudiocopy.ui.worker_thread import WorkerThread


def test_deleting_a_runner_while_it_works_cancels_the_work(qtbot: QtBot) -> None:
    # Qt aborts the process when a running QThread is deleted. A runner's
    # thread is not its child, so deleting the runner's owner is safe.
    owner = QObject()
    runner = TaskRunner(owner)
    entered = Event()
    cancelled: list[bool] = []

    def work(token: CancellationToken) -> None:
        entered.set()
        try:
            token.wait(10)
        except JobCancelled:
            cancelled.append(True)
            raise

    runner.start(work)
    assert entered.wait(5)
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    qtbot.waitUntil(lambda: not WorkerThread._running)
    assert cancelled == [True]


def test_a_finished_task_reports_once_and_its_thread_ends(qtbot: QtBot) -> None:
    owner = QObject()
    runner = TaskRunner(owner)
    results: list[TaskResult] = []
    runner.completed.connect(results.append)

    runner.start(lambda _token: 42)

    qtbot.waitUntil(lambda: bool(results) and not WorkerThread._running)
    assert [result.value for result in results] == [42]
    assert not runner.busy
