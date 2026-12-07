"""Vendor read commands on Linux, through a helper that pkexec runs as root.

The kernel refuses vendor opcodes from ordinary users. With vendor commands
allowed, the first vendor read starts vendor_helper.py through pkexec. The
desktop's polkit agent asks for an administrator password, and the helper
keeps serving this one drive until OpenAudioCopy ends. Every drive session
shares it, so the password is asked once per run and no restart is needed.
"""

import atexit
import base64
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from typing import IO, Protocol

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode

from ..scsi_sense import command_error
from .discovery import LinuxDevice

HELPER = Path(__file__).with_name("vendor_helper.py")
# The option a packaged program runs the bundled helper script with.
FROZEN_HELPER_OPTION = "--vendor-helper"
# pkexec's exit codes when the user dismisses or fails the password prompt.
NOT_AUTHORIZED = (126, 127)
NOT_GRANTED = "Administrator rights were not granted for vendor read commands"


class HelperProcess(Protocol):
    @property
    def stdin(self) -> IO[str] | None: ...

    @property
    def stdout(self) -> IO[str] | None: ...

    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def kill(self) -> None: ...


Launcher = Callable[[list[str]], HelperProcess]


def _launch(arguments: list[str]) -> HelperProcess:
    return subprocess.Popen(
        arguments,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )


def helper_arguments(device: LinuxDevice) -> list[str]:
    """The pkexec command line that starts the helper for one drive."""
    pkexec = shutil.which("pkexec")
    if pkexec is None:
        raise DeviceError(
            DeviceErrorCode.PERMISSION_DENIED,
            "Vendor read commands need administrator rights, and pkexec is "
            "not installed",
        )
    if Path("/.flatpak-info").exists():
        raise DeviceError(
            DeviceErrorCode.PERMISSION_DENIED,
            "Vendor read commands need administrator rights, which the Flatpak "
            "sandbox cannot grant",
        )
    drive = [device.path, str(device.major), str(device.minor)]
    if getattr(sys, "frozen", False):
        # A packaged build has no Python to run the script with; its own
        # program runs the bundled script, and an AppImage runs as its file.
        program = os.environ.get("APPIMAGE") or sys.executable
        return [pkexec, program, FROZEN_HELPER_OPTION, *drive]
    return [pkexec, sys.executable, "-I", str(HELPER), *drive]


class VendorChannel:
    """Vendor commands for one drive, sent by the root helper."""

    def __init__(self, device: LinuxDevice, launcher: Launcher | None = None) -> None:
        self._device = device
        # Looked up when the helper starts, not bound here.
        self._launcher = launcher
        self._process: HelperProcess | None = None
        self._lock = Lock()

    @staticmethod
    def needed() -> bool:
        """Whether this process lacks the right to send vendor commands itself."""
        return os.geteuid() != 0

    def command(self, cdb: bytes, capacity: int, cancel: CancellationToken) -> bytes:
        cancel.check()
        with self._lock:
            process = self._started()
            request: dict[str, object] = {
                "cdb": base64.b64encode(cdb).decode(),
                "capacity": capacity,
            }
            reply = self._exchange(process, request)
        cancel.check()
        return self._data(reply, capacity)

    def close(self) -> None:
        with self._lock:
            process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin is not None:
                process.stdin.close()
            process.wait(timeout=5)
        except OSError, subprocess.TimeoutExpired:
            process.kill()

    def _started(self) -> HelperProcess:
        if self._process is not None and self._process.poll() is None:
            return self._process

        launcher = self._launcher or _launch
        process = launcher(helper_arguments(self._device))
        first = self._line(process)
        if first is None:
            code = process.wait()
            if code in NOT_AUTHORIZED:
                raise DeviceError(DeviceErrorCode.PERMISSION_DENIED, NOT_GRANTED)
            raise DeviceError(
                DeviceErrorCode.PERMISSION_DENIED,
                f"The vendor command helper ended with exit code {code}",
            )
        greeting = json.loads(first)
        if not greeting.get("ready"):
            process.wait()
            raise DeviceError(
                DeviceErrorCode.PERMISSION_DENIED,
                f"The vendor command helper could not open the drive: "
                f"{greeting.get('error', 'unknown reason')}",
            )
        self._process = process
        return process

    def _exchange(
        self, process: HelperProcess, request: dict[str, object]
    ) -> dict[str, object]:
        try:
            assert process.stdin is not None
            process.stdin.write(json.dumps(request) + "\n")
            process.stdin.flush()
        except OSError as error:
            self._process = None
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "The vendor command helper stopped"
            ) from error
        line = self._line(process)
        if line is None:
            self._process = None
            raise DeviceError(
                DeviceErrorCode.READ_FAILED, "The vendor command helper stopped"
            )
        return json.loads(line)

    @staticmethod
    def _line(process: HelperProcess) -> str | None:
        if process.stdout is None:
            return None
        line = process.stdout.readline()
        return line or None

    @staticmethod
    def _data(reply: dict[str, object], capacity: int) -> bytes:
        error = reply.get("error")
        if error is not None:
            raise DeviceError(DeviceErrorCode.READ_FAILED, str(error))
        if reply.get("status"):
            sense = base64.b64decode(str(reply.get("sense", "")))
            raise command_error(sense)
        host = reply.get("host_status")
        if host:
            code = DeviceErrorCode.TIMEOUT if host == 3 else DeviceErrorCode.READ_FAILED
            raise DeviceError(code, f"SCSI host status {host}")
        data = base64.b64decode(str(reply.get("data", "")))
        if len(data) > capacity:
            raise DeviceError(
                DeviceErrorCode.INVALID_RESPONSE, "Invalid SCSI transfer lengths"
            )
        return data


# One helper per drive for the whole run, so the password is asked once.
_shared: dict[tuple[int, int], VendorChannel] = {}
_shared_lock = Lock()


def shared_channel(device: LinuxDevice) -> VendorChannel:
    """The drive's vendor channel, shared by every session until the app ends."""
    key = (device.major, device.minor)
    with _shared_lock:
        channel = _shared.get(key)
        if channel is None:
            channel = VendorChannel(device)
            _shared[key] = channel
        return channel


@atexit.register
def close_shared_channels() -> None:
    with _shared_lock:
        channels = list(_shared.values())
        _shared.clear()
    for channel in channels:
        channel.close()
