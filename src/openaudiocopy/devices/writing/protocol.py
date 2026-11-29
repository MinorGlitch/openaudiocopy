"""Bounded native messages; cancellation leaves finalization with the recorder."""

import json
import subprocess
import sys
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from typing import BinaryIO, cast

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.writing.devices import Progress, WriteProgress, WriteStage

MAX_LINE = 256 * 1024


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


def run_helper(
    request: Mapping[str, object],
    cancel: CancellationToken,
    progress: Progress,
    *,
    executable: Path | None = None,
    warning: Callable[[str], None] = lambda _: None,
) -> object:
    if executable is None:
        from openaudiocopy_writer import executable as writer_executable

        executable = writer_executable()
    cancel.check()
    payload = json.dumps({"protocol": 1, **request}, ensure_ascii=False).encode()
    if len(payload) > 1024**2:
        raise ValueError("The writing request exceeds its size limit")

    with TemporaryDirectory(
        prefix="oac-recorder-", ignore_cleanup_errors=True
    ) as directory:
        path = Path(directory) / "request.json"
        path.write_bytes(payload)
        process = subprocess.Popen(
            [str(executable), str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        assert process.stdin and process.stdout and process.stderr
        messages: Queue[bytes | None] = Queue(maxsize=64)
        errors = bytearray()
        output_thread = Thread(target=_read, args=(process.stdout, messages))
        error_thread = Thread(target=_errors, args=(process.stderr, errors))
        output_thread.start()
        error_thread.start()

        result: object = None
        terminal = ""
        failure = ""
        cancellation_sent = False
        while True:
            if (cancel.cancelled or failure) and not cancellation_sent:
                cancellation_sent = True
                try:
                    process.stdin.write(b"cancel\n")
                    process.stdin.flush()
                except OSError:
                    pass
            try:
                line = messages.get(timeout=0.05)
            except Empty:
                continue
            if line is None:
                break
            if failure:
                continue  # Drain while native cancellation/finalization settles.
            try:
                if len(line) > MAX_LINE:
                    raise ValueError("Recorder response exceeds the size limit")
                event = json.loads(line)
                if not isinstance(event, dict) or terminal:
                    raise ValueError("Invalid recorder response sequence")
                kind = event.get("event")
                if kind == "progress":
                    counts = [
                        event.get(key, 0) for key in ("completed", "total", "track")
                    ]
                    if any(type(n) is not int or n < 0 for n in counts):
                        raise ValueError("Invalid recorder progress")
                    done, total, track = cast(list[int], counts)
                    progress(
                        WriteProgress(
                            WriteStage(event["stage"]), done, total, track or None
                        )
                    )
                elif kind == "warning":
                    if not isinstance(event.get("message"), str):
                        raise ValueError("Invalid recorder warning")
                    warning(event["message"])
                elif kind == "result":
                    terminal, result = "result", event.get("value")
                elif kind == "cancelled":
                    terminal = "cancelled"
                elif kind == "error":
                    terminal = "error"
                    failure = str(event.get("message", "Recorder failed"))
                else:
                    raise ValueError("Unknown recorder response")
            except Exception as error:
                failure = str(error) or type(error).__name__

        # Never terminate an in-progress native write to make the dialog close.
        # The helper releases its native lock only after the device settles.
        # A helper that already exited leaves an undelivered cancellation in the
        # pipe buffer. Its exit status still decides the outcome.
        with suppress(OSError):
            process.stdin.close()
        returncode = process.wait()
        output_thread.join()
        error_thread.join()
        if failure:
            raise ValueError(failure)
        if terminal == "cancelled" and returncode == 2:
            raise JobCancelled("Disc writing cancelled")
        if terminal != "result" or returncode:
            detail = errors.decode(errors="replace").strip()
            raise ValueError(
                detail or "The recorder exited without a completion result"
            )
        return result
