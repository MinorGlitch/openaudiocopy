"""Keep Linux and macOS awake for exactly as long as a recorder process burns.

A suspend in the middle of a disc-at-once write ruins the disc. The Windows
helper holds its own execution state; on Linux and macOS the parent takes the
inhibitor and ties it to the helper's lifetime, not to its own. A recorder that
outlives the application, as it must to close the disc, keeps the system awake.

Failing to take an inhibitor never stops a burn. It becomes a warning on the
write result instead.
"""

import os
import subprocess
import sys
from collections.abc import Callable
from typing import Protocol

# logind keeps the lock while systemd-inhibit runs, and systemd-inhibit runs
# while cat waits for the end of its input. The recorder inherits the only
# writer of that input, so the lock lasts until the recorder exits.
# --no-ask-password: a polkit prompt must not hold up the burn; a refusal is
# reported instead.
LOGIND_INHIBIT = (
    "systemd-inhibit",
    "--what=sleep:idle",
    "--mode=block",
    "--no-ask-password",
    "--who=OpenAudioCopy",
    "--why=Writing an audio CD",
    "cat",
)

# -i prevents idle sleep; -s prevents system sleep while on AC power; -w ends
# the assertion when the given process exits.
CAFFEINATE = ("/usr/bin/caffeinate", "-i", "-s", "-w")

# An inhibitor whose recorder has exited ends at once. Waiting is bounded in
# case something else still holds its input.
SETTLE_SECONDS = 5.0


def _sleep_not_prevented(reason: str) -> str:
    return f"System sleep was not prevented during writing: {reason}"


class SleepInhibitor(Protocol):
    def start(self) -> tuple[int, ...]:
        """Take the inhibitor; return descriptors the recorder must inherit."""
        ...

    def attach(self, recorder_pid: int) -> None:
        """Tie the inhibitor to the recorder process that has just started."""
        ...

    def release(self, *, recorder_running: bool) -> None:
        """Give up the parent's share; the recorder's share ends with it."""
        ...


class NoSleepInhibitor:
    """For simulations, other commands, and Windows, where the helper holds it."""

    def start(self) -> tuple[int, ...]:
        return ()

    def attach(self, recorder_pid: int) -> None:
        pass

    def release(self, *, recorder_running: bool) -> None:
        pass


def _settle(
    process: subprocess.Popen[bytes], name: str, warning: Callable[[str], None]
) -> None:
    """Collect an inhibitor after its recorder exited; warn if it had failed."""
    with process:
        try:
            returncode = process.wait(timeout=SETTLE_SECONDS)
        except subprocess.TimeoutExpired:
            # The recorder is gone, so this guards nothing any more.
            process.kill()
            return
        assert process.stderr
        detail = process.stderr.read(4096).decode(errors="replace").strip()

    # Zero means the inhibitor held until its recorder exited. Anything else
    # means it was refused or ended early.
    if returncode:
        warning(_sleep_not_prevented(detail or f"{name} ended with {returncode}"))


class LogindSleepInhibitor:
    """A logind block on sleep and idle, held by systemd-inhibit."""

    def __init__(self, warning: Callable[[str], None]) -> None:
        self._warning = warning
        self._process: subprocess.Popen[bytes] | None = None
        self._writer: int | None = None

    def start(self) -> tuple[int, ...]:
        try:
            reader, writer = os.pipe()
        except OSError as error:
            reason = f"no pipe for systemd-inhibit ({error.strerror or error})"
            self._warning(_sleep_not_prevented(reason))
            return ()

        try:
            self._process = subprocess.Popen(
                LOGIND_INHIBIT,
                stdin=reader,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                # A terminal's Ctrl-C or hangup must not end the inhibitor
                # while the recorder, in its own session, keeps writing.
                start_new_session=True,
            )
        except OSError as error:
            os.close(writer)
            reason = f"systemd-inhibit could not be started ({error.strerror or error})"
            self._warning(_sleep_not_prevented(reason))
            return ()
        finally:
            os.close(reader)

        self._writer = writer
        return (writer,)

    def attach(self, recorder_pid: int) -> None:
        # The recorder now holds the only other writer.
        self._close_writer()

    def release(self, *, recorder_running: bool) -> None:
        self._close_writer()
        if self._process is None or recorder_running:
            return
        _settle(self._process, "systemd-inhibit", self._warning)

    def _close_writer(self) -> None:
        if self._writer is not None:
            os.close(self._writer)
            self._writer = None


class CaffeinateSleepAssertion:
    """A macOS power assertion that caffeinate holds until the recorder exits."""

    def __init__(self, warning: Callable[[str], None]) -> None:
        self._warning = warning
        self._process: subprocess.Popen[bytes] | None = None

    def start(self) -> tuple[int, ...]:
        return ()

    def attach(self, recorder_pid: int) -> None:
        try:
            self._process = subprocess.Popen(
                (*CAFFEINATE, str(recorder_pid)),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as error:
            reason = f"caffeinate could not be started ({error.strerror or error})"
            self._warning(_sleep_not_prevented(reason))

    def release(self, *, recorder_running: bool) -> None:
        if self._process is None or recorder_running:
            return
        _settle(self._process, "caffeinate", self._warning)


def sleep_inhibitor(warning: Callable[[str], None]) -> SleepInhibitor:
    if sys.platform == "linux":
        return LogindSleepInhibitor(warning)
    if sys.platform == "darwin":
        return CaffeinateSleepAssertion(warning)
    return NoSleepInhibitor()
