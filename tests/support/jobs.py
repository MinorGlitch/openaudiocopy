"""Waiting for an extraction job to finish, in its window or from its engine."""

from collections.abc import Sized
from typing import Protocol

from pytestqt.qtbot import QtBot

from openaudiocopy.core.jobs.model import JobResult

# A job's work takes a few seconds, and a loaded CI runner occasionally takes
# many times that. A job that hangs is still reported: the wait records every
# thread when it times out (tests/conftest.py), and pytest-timeout ends it.
JOB_SECONDS = 120


class ShowsJob(Protocol):
    job_result: JobResult | None


def wait_for_completion(qtbot: QtBot, results: Sized) -> None:
    """Wait until an engine's completed signal has delivered a job's result."""
    qtbot.waitUntil(lambda: len(results) > 0, timeout=JOB_SECONDS * 1000)


def wait_for_job(qtbot: QtBot, window: ShowsJob) -> JobResult:
    """Wait until the window has its job's result, and return it."""
    qtbot.waitUntil(lambda: window.job_result is not None, timeout=JOB_SECONDS * 1000)
    result = window.job_result
    assert result is not None
    return result
