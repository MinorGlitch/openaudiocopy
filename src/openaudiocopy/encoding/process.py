"""Bounded binary process I/O and cancellable process-tree ownership."""

import os
import re
import signal
import subprocess
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from typing import BinaryIO

from openaudiocopy.core.control import CancellationToken, ChangeSignal, wait_until


class EncoderError(Exception):
    pass


# Windows limits ordinary paths to 259 characters. A drive path longer than
# that is passed in its extended-length form, which tools that open files
# with the wide-character functions accept, such as FLAC. LAME opens files
# with the narrow functions and cannot use such a path in either form.
LONG_PATH = 260
DRIVE_PATH = re.compile(r"[A-Za-z]:\\")


def windows_argument(argument: str) -> str:
    """The argument, with a long absolute drive path in extended-length form."""
    if len(argument) < LONG_PATH or not DRIVE_PATH.match(argument):
        return argument
    return "\\\\?\\" + argument


@dataclass(frozen=True, slots=True)
class ProcessResult:
    stdout: bytes
    stderr: bytes
    exit_code: int = 0


def run_process(
    arguments: Sequence[str],
    cancel: CancellationToken,
    *,
    cwd: Path | None = None,
    stdout_sink: Callable[[bytes], None] | None = None,
    timeout: float = 3600,
    check_exit_code: bool = True,
) -> ProcessResult:
    cancel.check()
    if not arguments or not Path(arguments[0]).is_absolute():
        raise ValueError("Encoder executable must have an absolute path")
    if os.name == "nt" and Path(arguments[0]).suffix.lower() != ".exe":
        raise ValueError("Select an encoder executable (.exe), not a shell script")
    flags = 0x08000000 | 0x00000004 if os.name == "nt" else 0
    command = list(arguments)
    if os.name == "nt":
        command = [command[0], *(windows_argument(item) for item in command[1:])]
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        shell=False,
        start_new_session=os.name != "nt",
        creationflags=flags,
    )
    windows_job = None
    outputs = [bytearray(), bytearray()]
    errors: list[BaseException] = []
    threads = []
    terminated = False
    # Exit and stream failures wake the owner; cancellation wakes it through
    # the token.
    changed = ChangeSignal()

    def drain(stream: BinaryIO, index: int) -> None:
        try:
            while block := stream.read(64 * 1024):
                if index == 0 and stdout_sink is not None:
                    stdout_sink(block)
                else:
                    outputs[index].extend(block)
                    del outputs[index][:-65536]
        except BaseException as error:
            errors.append(error)
            changed.notify()

    def watch_exit() -> None:
        process.wait()
        changed.notify()

    def settled() -> bool:
        cancel.check()
        if errors:
            raise errors[0]
        return process.poll() is not None

    def terminate() -> None:
        nonlocal terminated
        if terminated:
            return
        terminated = True
        if windows_job is not None:
            windows_job.close()
        elif os.name != "nt":
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    try:
        if os.name == "nt":
            import psutil

            from .windows_job import WindowsJob

            windows_job = WindowsJob(process.pid)
            psutil.Process(process.pid).resume()
        assert process.stdout is not None and process.stderr is not None
        for index, stream in enumerate((process.stdout, process.stderr)):
            thread = Thread(target=drain, args=(stream, index), daemon=True)
            threads.append(thread)
            thread.start()
        watcher = Thread(target=watch_exit, daemon=True)
        threads.append(watcher)
        watcher.start()
        if not wait_until(settled, cancel, changed, timeout=timeout):
            raise EncoderError("Encoder exceeded its time limit")
        # A descendant must not keep redirected handles open after the encoder exits.
        terminate()
        for thread in threads:
            thread.join(timeout=10)
            if thread.is_alive():
                raise EncoderError("Encoder output stream did not close")
        cancel.check()
        if errors:
            raise errors[0]
        if process.returncode and check_exit_code:
            detail = outputs[1].decode("utf-8", errors="replace").strip()
            raise EncoderError(
                f"Encoder exited with code {process.returncode}: {detail}"
            )
        return ProcessResult(bytes(outputs[0]), bytes(outputs[1]), process.returncode)
    finally:
        terminate()
        for thread in threads:
            thread.join(timeout=10)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
