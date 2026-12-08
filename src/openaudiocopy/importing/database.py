"""Run an isolated legacy reader, then retain only validated native records."""

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.library.model import DiscRecord

from .limits import (
    MAX_INPUT_BYTES,
    MAX_LINE_BYTES,
    MAX_OUTPUT_BYTES,
    MAX_ROWS,
    MAX_WORKER_MEMORY,
    MAX_WORKER_SECONDS,
)
from .model import ImportNote
from .transport import decode_record


@dataclass(frozen=True, slots=True)
class LibraryImport:
    records: tuple[DiscRecord, ...]
    notes: tuple[ImportNote, ...]


def prepare_database(
    source: Path, cancel: CancellationToken | None = None
) -> LibraryImport:
    token = cancel or CancellationToken()
    token.check()

    if not source.is_file() or not 4096 <= source.stat().st_size <= MAX_INPUT_BYTES:
        raise ValueError("Select an EAC database between 4 KiB and 256 MiB")

    with tempfile.TemporaryDirectory(prefix="openaudiocopy-import-") as temporary:
        directory = Path(temporary)
        snapshot = directory / "source.sdf"

        # The parser receives a private read-only copy, never the user's source.
        with source.open("rb") as incoming, snapshot.open("xb") as outgoing:
            size = 0

            while chunk := incoming.read(1024 * 1024):
                token.check()
                size += len(chunk)

                if size > MAX_INPUT_BYTES:
                    raise ValueError("Database exceeds the import size limit")

                outgoing.write(chunk)

        snapshot.chmod(0o400)

        try:
            _run_reader(snapshot, directory, token)
            result = _read_result(directory, token)
        finally:
            # Windows refuses to remove read-only files during directory cleanup.
            snapshot.chmod(0o600)

    return result


def _run_reader(source: Path, directory: Path, token: CancellationToken) -> None:
    if getattr(sys, "frozen", False):
        command = [sys.executable, "--database-worker"]
    else:
        command = [sys.executable, "-I", "-m", "openaudiocopy.importing.eac.worker"]

    command.extend([str(source), str(directory)])

    started = time.monotonic()
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=directory,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )

    try:
        try:
            monitor = psutil.Process(process.pid)
        except psutil.NoSuchProcess:
            monitor = None

        while process.poll() is None:
            token.wait(0.05)

            try:
                if (
                    monitor is not None
                    and monitor.memory_info().rss > MAX_WORKER_MEMORY
                ):
                    raise ValueError("Database import exceeded its memory limit")
            except psutil.NoSuchProcess:
                pass

            if time.monotonic() - started > MAX_WORKER_SECONDS:
                raise ValueError("Database import exceeded its time limit")

            if (
                sum(
                    path.stat().st_size
                    for path in directory.iterdir()
                    if path.is_file()
                )
                > MAX_INPUT_BYTES + MAX_OUTPUT_BYTES + 1024 * 1024
            ):
                raise ValueError("Database import exceeded its output limit")

        token.check()

        if process.returncode != 0:
            error = directory / "error.txt"
            message = (
                error.read_text(encoding="utf-8")
                if error.is_file() and error.stat().st_size < 4096
                else "The database reader stopped before finishing."
            )
            raise ValueError(message)
    finally:
        _stop(process, monitor)


def _stop(process: subprocess.Popen[bytes], monitor: psutil.Process | None) -> None:
    """Stop the reader and every process it started, and wait for all of them.

    A Python launcher, such as a virtual environment's python.exe on Windows,
    runs the interpreter as its child. Until that child has exited too, it keeps
    the staging folder open as its working directory, and Windows refuses to
    remove it.
    """
    descendants: list[psutil.Process] = []
    if monitor is not None:
        with contextlib.suppress(psutil.NoSuchProcess):
            descendants = monitor.children(recursive=True)

    if process.poll() is None:
        process.kill()
    process.wait()

    for child in descendants:
        with contextlib.suppress(psutil.NoSuchProcess):
            child.kill()
    psutil.wait_procs(descendants, timeout=10)


def _read_result(directory: Path, token: CancellationToken) -> LibraryImport:
    complete = directory / "complete.json"
    if not complete.is_file() or complete.stat().st_size > 1024 * 1024:
        raise ValueError("Database reader did not complete")

    summary = json.loads(complete.read_text(encoding="utf-8"))
    if (
        not isinstance(summary, dict)
        or set(summary) != {"count", "notes"}
        or type(summary["count"]) is not int
        or not 0 <= summary["count"] <= MAX_ROWS
    ):
        raise ValueError("Invalid database reader result")

    records = []
    total = 0

    with (directory / "records.jsonl").open("rb") as stream:
        while line := stream.readline(MAX_LINE_BYTES + 1):
            token.check()
            total += len(line)

            if (
                len(line) > MAX_LINE_BYTES
                or total > MAX_OUTPUT_BYTES
                or len(records) >= MAX_ROWS
            ):
                raise ValueError("Decoded database exceeds the import size limit")

            records.append(decode_record(line.decode("utf-8")))

    if len(records) != summary["count"]:
        raise ValueError("Incomplete database reader result")

    notes = tuple(ImportNote(**item) for item in summary["notes"])
    return LibraryImport(tuple(records), notes)
