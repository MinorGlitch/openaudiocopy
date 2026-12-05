"""Bounded native messages; cancellation leaves finalization with the recorder.

Only the user's cancellation reaches a running recorder. A failing observer
callback or an untrustworthy message must not abort a burn: a CD-R aborted
mid-write is ruined, while one that finishes may well be good.
"""

import json
import logging
import subprocess
import sys
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from typing import BinaryIO, cast

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.writing.devices import (
    Progress,
    RecorderFailure,
    WriteProgress,
    WriteStage,
)

from .sleep_prevention import NoSleepInhibitor, SleepInhibitor, sleep_inhibitor

MAX_LINE = 256 * 1024
MAX_DIAGNOSTICS = 500

logger = logging.getLogger(__name__)


def _read(stream: BinaryIO, messages: Queue[bytes | None]) -> None:
    try:
        while line := stream.readline(MAX_LINE + 1):
            messages.put(line)
    finally:
        messages.put(None)
        stream.close()


def _errors(stream: BinaryIO, saved: bytearray) -> None:
    try:
        while block := stream.read(4096):
            saved.extend(block[: max(0, 65536 - len(saved))])
    finally:
        stream.close()


def _diagnostic_line(event: Mapping[str, object]) -> str:
    severity, code, message = (
        event.get(key) for key in ("severity", "code", "message")
    )
    if (
        not isinstance(severity, str)
        or not isinstance(code, str)
        or not isinstance(message, str)
        or len(severity) > 32
        or len(code) > 32
    ):
        raise ValueError("Invalid recorder diagnostic")
    return f"{severity} {code}: {message}"


def _progress(event: Mapping[str, object]) -> WriteProgress:
    counts = [event.get(key, 0) for key in ("completed", "total", "track")]
    if any(type(n) is not int for n in counts):
        raise ValueError("Invalid recorder progress")
    done, total, track = cast(list[int], counts)

    # A backend that cannot measure its position may report it as negative, as
    # DiscRecording is understood to with -1. That is an indeterminate stage,
    # never a reason to stop a running recorder.
    if done < 0 or total < 0:
        done = 0
        total = 0
    buffer = event.get("buffer")
    if buffer is not None and (type(buffer) is not int or not 0 <= buffer <= 100):
        raise ValueError("Invalid recorder buffer level")
    return WriteProgress(
        WriteStage(event["stage"]),
        done,
        total,
        track if track > 0 else None,
        buffer,
    )


def _decode(line: bytes) -> tuple[str, object]:
    """Validate one recorder event; return its kind and checked payload."""
    if len(line) > MAX_LINE:
        raise ValueError("Recorder response exceeds the size limit")
    event = json.loads(line)
    if not isinstance(event, dict):
        raise ValueError("Invalid recorder response sequence")
    kind = event.get("event")
    if kind == "progress":
        return kind, _progress(event)
    if kind == "diagnostic":
        return kind, _diagnostic_line(event)
    if kind == "warning":
        if not isinstance(event.get("message"), str):
            raise ValueError("Invalid recorder warning")
        return kind, event["message"]
    if kind == "result":
        return kind, event.get("value")
    if kind == "cancelled":
        return kind, None
    if kind == "error":
        return kind, str(event.get("message", "Recorder failed"))
    raise ValueError("Unknown recorder response")


def run_helper(
    request: Mapping[str, object],
    cancel: CancellationToken,
    progress: Progress,
    *,
    executable: Path | None = None,
    warning: Callable[[str], None] = lambda _: None,
    diagnostic: Callable[[str], None] = lambda _: None,
    prevent_sleep: bool = False,
) -> object:
    if executable is None:
        from openaudiocopy_writer import executable as writer_executable

        executable = writer_executable()
    cancel.check()
    payload = json.dumps({"protocol": 1, **request}, ensure_ascii=False).encode()
    if len(payload) > 1024**2:
        raise ValueError("The writing request exceeds its size limit")

    inhibitor: SleepInhibitor = NoSleepInhibitor()
    if prevent_sleep:
        inhibitor = sleep_inhibitor(warning)
    with TemporaryDirectory(
        prefix="oac-recorder-", ignore_cleanup_errors=True
    ) as directory:
        path = Path(directory) / "request.json"
        path.write_bytes(payload)
        process: subprocess.Popen[bytes] | None = None
        inherited = inhibitor.start()
        try:
            process = subprocess.Popen(
                [str(executable), str(path)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=inherited,
                creationflags=(
                    subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                ),
                # A terminal's Ctrl-C reaches every process in the foreground
                # group. The recorder must stop through the cancellation pipe
                # instead, so that it settles the drive and releases the tray.
                start_new_session=sys.platform != "win32",
            )
            inhibitor.attach(process.pid)
            return _exchange(process, cancel, progress, warning, diagnostic)
        finally:
            # A recorder still running here keeps its share of the inhibitor,
            # which ends when the recorder itself exits.
            inhibitor.release(
                recorder_running=process is not None and process.poll() is None
            )


def _exchange(
    process: subprocess.Popen[bytes],
    cancel: CancellationToken,
    progress: Progress,
    warning: Callable[[str], None],
    diagnostic: Callable[[str], None],
) -> object:
    assert process.stdin and process.stdout and process.stderr
    messages: Queue[bytes | None] = Queue(maxsize=64)
    errors = bytearray()
    diagnostics: deque[str] = deque(maxlen=MAX_DIAGNOSTICS)
    output_thread = Thread(target=_read, args=(process.stdout, messages))
    error_thread = Thread(target=_errors, args=(process.stderr, errors))
    output_thread.start()
    error_thread.start()

    observer_error: Exception | None = None

    def notify[T](callback: Callable[[T], None], value: T) -> None:
        # The parent's callbacks only observe the recorder. Their failure is
        # this application's fault and never a reason to stop a burn.
        nonlocal observer_error
        try:
            callback(value)
        except Exception as error:
            if observer_error is None:
                logger.exception("A recorder observer failed; the recorder continues")
                observer_error = error

    result: object = None
    terminal = ""
    failure = ""
    cancellation_sent = False
    while True:
        if cancel.cancelled and not cancellation_sent:
            cancellation_sent = True
            with suppress(OSError):
                process.stdin.write(b"cancel\n")
                process.stdin.flush()
        try:
            line = messages.get(timeout=0.05)
        except Empty:
            continue
        if line is None:
            break
        if failure:
            # Drain until the recorder exits. A message that could not be
            # trusted does not cancel: the recorder finishes or fails on its
            # own, and the user can still cancel meanwhile.
            continue
        try:
            kind, value = _decode(line)
            if terminal:
                raise ValueError("Invalid recorder response sequence")
        except Exception as error:
            failure = str(error) or type(error).__name__
            continue

        if kind == "progress":
            notify(progress, cast(WriteProgress, value))
        elif kind == "diagnostic":
            diagnostics.append(cast(str, value))
            notify(diagnostic, cast(str, value))
        elif kind == "warning":
            notify(warning, cast(str, value))
        elif kind == "result":
            terminal = "result"
            result = value
        elif kind == "cancelled":
            terminal = "cancelled"
        else:
            terminal = "error"
            failure = cast(str, value)

    # Never terminate an in-progress native write to make the dialog close.
    # The helper releases its native lock only after the device settles.
    # A helper that already exited leaves an undelivered cancellation in the
    # pipe buffer. Its exit status still decides the outcome.
    with suppress(OSError):
        process.stdin.close()
    returncode = process.wait()
    output_thread.join()
    error_thread.join()

    outcome: Exception | None = None
    if failure:
        outcome = RecorderFailure(failure, tuple(diagnostics))
    elif terminal == "cancelled" and returncode == 2:
        outcome = JobCancelled("Disc writing cancelled")
    elif terminal != "result" or returncode:
        detail = errors.decode(errors="replace").strip()
        outcome = RecorderFailure(
            detail or "The recorder exited without a completion result",
            tuple(diagnostics),
        )

    # The recorder's own outcome decides the result. A failed observer is
    # reported beside it, never in place of it.
    if outcome is not None:
        if observer_error is not None:
            outcome.add_note(f"A recorder observer failed: {observer_error}")
        raise outcome
    if observer_error is not None:
        notify(warning, f"Recorder progress could not be shown: {observer_error}")
    return result
