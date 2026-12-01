"""Terminal interrupts close normally, including cancellation and worker cleanup."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from openaudiocopy.ui.shutdown_signals import shutdown_on_signals


def test_close_is_deferred_and_nested_interrupts_are_coalesced(qtbot: QtBot) -> None:
    previous = signal.getsignal(signal.SIGINT)
    calls = []

    def request_interrupt() -> None:
        handler = signal.getsignal(signal.SIGINT)
        assert callable(handler)
        handler(signal.SIGINT, None)

    def close() -> None:
        calls.append("close")
        request_interrupt()
        qtbot.wait(250)
        assert calls == ["close"]

    with shutdown_on_signals(close):
        request_interrupt()
        assert not calls
        qtbot.waitUntil(lambda: bool(calls))
        qtbot.wait(200)
        assert calls == ["close"]

    assert signal.getsignal(signal.SIGINT) == previous


def test_handlers_restore_when_event_loop_raises(qtbot: QtBot) -> None:
    previous = {n: signal.getsignal(n) for n in (signal.SIGINT, signal.SIGTERM)}
    calls = []
    with (
        pytest.raises(ValueError, match="test failure"),
        shutdown_on_signals(lambda: calls.append("close")),
    ):
        handler = signal.getsignal(signal.SIGINT)
        assert callable(handler)
        handler(signal.SIGINT, None)
        raise ValueError("test failure")

    qtbot.wait(200)
    assert not calls
    assert all(signal.getsignal(n) == h for n, h in previous.items())


@pytest.mark.process
@pytest.mark.skipif(
    os.name == "nt", reason="POSIX process signals; Qt routing is portable"
)
@pytest.mark.parametrize("number", (signal.SIGINT, signal.SIGTERM))
@pytest.mark.parametrize("scenario", ("idle", "extraction", "veto"))
def test_process_interrupt_runs_full_shutdown(
    tmp_path: Path, number: signal.Signals, scenario: str
) -> None:
    helper = Path(__file__).with_name("shutdown_signal_child.py")
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    with (tmp_path / "stderr").open("w+") as errors:
        process = subprocess.Popen(
            [sys.executable, str(helper), str(tmp_path), scenario],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=errors,
        )

        def wait_for(name: str) -> None:
            deadline = time.monotonic() + 15
            while not (tmp_path / name).exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    errors.seek(0)
                    pytest.fail(f"Child did not reach {name}: {errors.read()}")
                time.sleep(0.01)

        try:
            wait_for("ready")
            process.send_signal(number)
            if scenario == "extraction":
                wait_for("cleaning")
                for _ in range(5):
                    process.send_signal(number)
                    time.sleep(0.03)
                assert process.poll() is None
                (tmp_path / "release").touch()
            elif scenario == "veto":
                wait_for("refused")
                time.sleep(0.2)
                assert process.poll() is None
                process.send_signal(number)

            process.wait(timeout=15)
            errors.seek(0)
            stderr = errors.read()
            assert process.returncode == 0, stderr
            assert (tmp_path / "finished").exists(), stderr
            assert "Traceback" not in stderr
            assert "KeyboardInterrupt" not in stderr
            assert "Destroyed while thread" not in stderr
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
