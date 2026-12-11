"""Portable test identifiers and isolated application state."""

import faulthandler
import hashlib
import ipaddress
import os
import shutil
import socket
import sys
import tempfile
import time
from collections.abc import Buffer, Callable, Generator
from pathlib import Path
from typing import NoReturn, TextIO

import pytest
from PySide6.QtCore import QCoreApplication, QStandardPaths
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.exceptions import TimeoutError as WaitTimeout
from pytestqt.qtbot import QtBot
from pytestqt.wait_signal import SignalBlocker

from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.shortcuts import current_platform
from openaudiocopy.external.dns import AddressInfo
from openaudiocopy.ui.beginner import beginner_menus
from openaudiocopy.ui.shortcuts import shortcut_bindings

# Qt resolves its standard locations from the home directory. Give every test
# process its own home before any Qt location is read, so tests never write
# configuration, caches or music folders beneath the user's real home.
TEST_HOME = Path(tempfile.mkdtemp(prefix="openaudiocopy-test-home-"))
for variable in ("HOME", "USERPROFILE"):
    os.environ[variable] = str(TEST_HOME)
for variable, folder in (
    ("XDG_CONFIG_HOME", ".config"),
    ("XDG_DATA_HOME", ".local/share"),
    ("XDG_CACHE_HOME", ".cache"),
    ("XDG_STATE_HOME", ".local/state"),
):
    os.environ[variable] = str(TEST_HOME / folder)
QStandardPaths.setTestModeEnabled(True)

type SocketAddress = tuple[object, ...] | str | int | Buffer

collect_ignore = ["support"]
# Linux's vendor-command helper imports fcntl, which Windows does not have.
if sys.platform == "win32":
    collect_ignore.append("hardware/test_vendor_channel.py")
# Fixtures and options shared by test modules in several directories.
pytest_plugins = [
    "support.editor",
    "support.sharding",
    "support.windows",
    "support.writing",
]


# Each xdist worker's crash log, open while the worker runs.
CRASH_LOG = pytest.StashKey[TextIO]()
QT_MESSAGES = pytest.StashKey[Callable[..., None]]()
# A test still running after this long has every thread recorded. The dump
# comes from faulthandler's own thread, so it works even while a hung call
# holds the interpreter lock.
STALL_SECONDS = 120
# The default limit of a qtbot wait; WaitingQtBot explains it.
WAIT_SECONDS = 120


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    """Keep the reason a test worker crashed or stalled.

    A worker's own output is lost when its process dies, so each xdist worker
    writes its crash and stall reports to build/test-crashes, which CI prints
    when tests fail.
    """
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if worker is not None:
        folder = Path(__file__).resolve().parents[1] / "build/test-crashes"
        folder.mkdir(parents=True, exist_ok=True)
        # A replacement for a crashed worker takes its name; the process ID
        # keeps the crashed worker's log.
        stream = (folder / f"{worker}-{os.getpid()}.log").open("w", encoding="utf-8")
        config.stash[CRASH_LOG] = stream
        faulthandler.enable(file=stream, all_threads=True)
    install_qt_messages(config)


def install_qt_messages(config: pytest.Config) -> None:
    """Show Qt's messages with the test, and keep its fatal ones.

    Qt reports a fatal error and then ends the process; on Windows it does so
    at once, without a signal Python's fault handler could catch. Critical and
    fatal messages therefore also go to the crash log, before Qt exits.
    """
    from PySide6.QtCore import QMessageLogContext, QtMsgType, qInstallMessageHandler

    def handle(mode: QtMsgType, _context: QMessageLogContext, message: str) -> None:
        sys.stderr.write(f"Qt {mode.name}: {message}\n")
        stream = config.stash.get(CRASH_LOG, None)
        if stream is not None and mode in (
            QtMsgType.QtCriticalMsg,
            QtMsgType.QtFatalMsg,
        ):
            stream.write(f"Qt {mode.name}: {message}\n")
            stream.flush()

    config.stash[QT_MESSAGES] = handle
    qInstallMessageHandler(handle)


def pytest_unconfigure(config: pytest.Config) -> None:
    stream = config.stash.get(CRASH_LOG, None)
    if stream is not None:
        faulthandler.cancel_dump_traceback_later()
        faulthandler.disable()
        stream.close()
    shutil.rmtree(TEST_HOME, ignore_errors=True)


def record_stacks(config: pytest.Config, reason: str) -> None:
    """Write every thread's stack to the worker's crash log."""
    stream = config.stash.get(CRASH_LOG, None)
    if stream is None:
        return
    stream.write(f"\n{reason}\n")
    stream.flush()
    faulthandler.dump_traceback(file=stream, all_threads=True)
    stream.flush()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(
    item: pytest.Item, nextitem: pytest.Item | None
) -> Generator[None, object, object]:
    """Record every thread when a test, its setup or its clean-up stalls."""
    stream = item.config.stash.get(CRASH_LOG, None)
    if stream is None:
        return (yield)
    stream.write(f"\nRunning {item.nodeid}\n")
    stream.flush()
    faulthandler.dump_traceback_later(STALL_SECONDS, file=stream)
    try:
        return (yield)
    finally:
        faulthandler.cancel_dump_traceback_later()


class WaitingQtBot(QtBot):
    """pytest-qt's bot, with waits sized for a loaded machine.

    The tests wait for work on other threads: extraction jobs, lookups,
    playback and file tasks. That work takes milliseconds to a few seconds,
    and a loaded CI runner occasionally takes many times that. A wait returns
    as soon as its condition holds, so the limit only decides how long a
    failing test takes to report. A test that checks that something happens
    promptly passes its own, shorter limit.
    """

    def waitUntil(
        self,
        callback: Callable[[], bool | None],
        *,
        timeout: int = WAIT_SECONDS * 1000,
    ) -> None:
        try:
            super().waitUntil(callback, timeout=timeout)
        except WaitTimeout:
            # Record every thread while the work the wait was for still runs;
            # the test's own clean-up would end it first.
            record_stacks(
                self._request.config,
                f"Threads when a wait timed out in {self._request.node.nodeid}",
            )
            raise

    def waitSignal(
        self,
        signal: object,
        *,
        timeout: int = WAIT_SECONDS * 1000,
        raising: bool | None = None,
        check_params_cb: Callable[..., bool] | None = None,
    ) -> SignalBlocker:
        return super().waitSignal(
            signal,
            timeout=timeout,
            raising=raising,
            check_params_cb=check_params_cb,
        )


@pytest.fixture
def qtbot(qapp: QApplication, request: pytest.FixtureRequest) -> QtBot:
    return WaitingQtBot(request)


def pytest_make_parametrize_id(val: object) -> str | None:
    # Pytest exports test IDs in an environment variable. Full PCM buffers exceed
    # the Windows limit, so identify large byte fixtures by size and digest.
    if isinstance(val, bytes) and len(val) > 32:
        return f"bytes-{len(val)}-{hashlib.sha256(val).hexdigest()[:12]}"
    return None


class NoDrives:
    """A computer without optical drives, for windows a test does not give one."""

    def discover(self, cancel: object) -> tuple[()]:
        return ()

    def connect(self, identifier: str, cancel: object) -> NoReturn:
        raise DeviceError(DeviceErrorCode.DISCONNECTED, "No optical drive in tests")


def refuse_vendor_helper(arguments: list[str]) -> object:
    raise AssertionError(
        "A test tried to start the root helper: " + " ".join(arguments)
    )


@pytest.fixture(autouse=True)
def no_real_drives(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests away from the computer's own CD drives and recorders.

    A window without a virtual or scripted drive would otherwise poll the real
    drive, which slows parallel tests and touches the user's disc.
    """
    from openaudiocopy.devices.hardware import service
    from openaudiocopy.devices.hardware.linux import vendor_channel
    from openaudiocopy.devices.writing.native import NativeWriter

    monkeypatch.setattr(service, "platform_backend", NoDrives)
    monkeypatch.setattr(NativeWriter, "discover", lambda _self, _cancel: ())
    # The vendor command helper runs as root through pkexec and opens the
    # drive; a test must never start it.
    monkeypatch.setattr(vendor_channel, "_launch", refuse_vendor_helper)


@pytest.fixture(autouse=True)
def drive_checks_without_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Check a window's drive only when the test's own actions do.

    A window checks its drive every two seconds, and a command given during a
    check waits for it to finish. On a timer, a slow machine would sometimes
    defer a test's command past the assertion that follows it. The tests of
    drive checks and of that wait start the checks themselves.
    """
    from openaudiocopy.ui.controller import WindowController
    from openaudiocopy.ui.media_controller import MediaController

    original = MediaController.__init__

    def without_timer(self: MediaController, controller: WindowController) -> None:
        original(self, controller)
        self.timer.stop()

    monkeypatch.setattr(MediaController, "__init__", without_timer)


@pytest.fixture(autouse=True)
def isolated_extraction_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "openaudiocopy.ui.persistence_controller.library_directory",
        lambda: tmp_path / "app-data",
    )


@pytest.fixture(autouse=True)
def extraction_cancel_confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer Yes to "Do you really want to cancel extraction?".

    Many tests cancel or close a running extraction. Tests of the question
    itself restore `cancel_confirmed` from `engine_extraction`.
    """
    from openaudiocopy.ui.workflows import engine_extraction

    monkeypatch.setattr(engine_extraction, "cancel_confirmed", lambda _parent: True)


@pytest.fixture(autouse=True)
def no_system_power_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test must never shut down, restart or hibernate the computer."""
    from openaudiocopy.application.power import PowerAction, SystemPower

    def refuse(_self: SystemPower, action: PowerAction) -> None:
        raise AssertionError(f"A test asked the computer to {action.value}")

    monkeypatch.setattr(SystemPower, "perform", refuse)


@pytest.fixture(autouse=True)
def no_real_trash(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test must never move files into the user's trash."""
    from openaudiocopy.ui.workflows import existing_outputs

    def refuse(path: Path) -> None:
        raise AssertionError(f"A test moved {path} to the trash")

    monkeypatch.setattr(existing_outputs, "move_to_trash", refuse)


@pytest.fixture(autouse=True)
def virtual_drive_timing(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read virtual discs without simulated drive delays unless a test asks."""
    if request.node.get_closest_marker("real_timing") is None:
        monkeypatch.setenv("OPENAUDIOCOPY_VIRTUAL_FAST", "1")
    else:
        monkeypatch.delenv("OPENAUDIOCOPY_VIRTUAL_FAST", raising=False)


def _is_local_host(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host is None or host == "localhost":
        return True
    if not isinstance(host, str):
        return False

    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """Fail any test that resolves or connects to a host other than loopback.

    The attempt is refused where it happens and reported again at teardown,
    because the code under test may catch the refusal as a transport error.
    """
    attempts: list[str] = []
    resolve = socket.getaddrinfo
    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex

    def refuse(host: object) -> None:
        attempts.append(str(host))
        raise OSError(f"Tests must not use the network: {host}")

    def guarded_resolve(
        host: bytes | str | None,
        port: bytes | int | str | None,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[AddressInfo]:
        if not _is_local_host(host):
            refuse(host)
        return resolve(host, port, family, type, proto, flags)

    def remote(address: SocketAddress) -> object | None:
        if isinstance(address, tuple) and not _is_local_host(address[0]):
            return address[0]
        return None

    def guarded_connect(self: socket.socket, address: SocketAddress) -> None:
        if (host := remote(address)) is not None:
            refuse(host)
        connect(self, address)

    def guarded_connect_ex(self: socket.socket, address: SocketAddress) -> int:
        if (host := remote(address)) is not None:
            refuse(host)
        return connect_ex(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_resolve)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    yield

    if attempts:
        pytest.fail(f"Test attempted network access: {', '.join(attempts)}")


@pytest.fixture(autouse=True)
def default_shortcuts() -> Generator[None]:
    """Start and end each test with the default shortcuts of this system."""
    yield
    if isinstance(QApplication.instance(), QApplication):
        bindings = shortcut_bindings()
        bindings.platform = current_platform()
        bindings.refresh(None)


@pytest.fixture(autouse=True)
def full_menus() -> Generator[None]:
    """End each test with beginner mode's menus off in every window."""
    yield
    if isinstance(QApplication.instance(), QApplication):
        beginner_menus().refresh(lambda _key: False)


def _finish_closing(widget: QWidget) -> None:
    widget.close()
    deadline = time.monotonic() + 5

    # processEvents leaves deferred deletions pending, unlike a nested event loop.
    while widget.isVisible() and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.005)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    # pytest-qt closes each registered widget and schedules its deletion in the
    # same step. A window that defers closing until its worker threads stop would
    # be deleted with a thread still running, which aborts the process.
    for reference, before_close in getattr(item, "qt_widgets", ()):
        widget = reference()
        if widget is not None and before_close is None and widget.isVisible():
            _finish_closing(widget)

    return (yield)
