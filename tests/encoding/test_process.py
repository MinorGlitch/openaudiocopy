"""Real process I/O, cancellation and descendant lifetime on each host OS."""

import ctypes
import sys
import time
from pathlib import Path
from threading import Thread

import psutil
import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.encoding.process import EncoderError, run_process
from openaudiocopy.encoding.windows_job import _BasicLimits, _ExtendedLimits


@pytest.mark.process
def test_large_output_is_drained_and_logs_are_bounded() -> None:
    result = run_process(
        (
            sys.executable,
            "-c",
            "import os; os.write(1,b'a'*300000); os.write(2,b'b'*300000)",
        ),
        CancellationToken(),
        timeout=10,
    )
    assert result.stdout == b"a" * 65536 and result.stderr == b"b" * 65536


@pytest.mark.process
def test_streaming_sink_preserves_all_bytes_and_errors_stop_process() -> None:
    blocks: list[bytes] = []
    run_process(
        (sys.executable, "-c", "import os; os.write(1,b'a'*300000)"),
        CancellationToken(),
        stdout_sink=blocks.append,
    )
    assert b"".join(blocks) == b"a" * 300000

    def broken_sink(_block: bytes) -> None:
        raise ValueError("sink rejected data")

    started = time.monotonic()
    with pytest.raises(ValueError, match="sink rejected"):
        run_process(
            (
                sys.executable,
                "-c",
                "import os,time; os.write(1,b'a'*300000); time.sleep(30)",
            ),
            CancellationToken(),
            stdout_sink=broken_sink,
        )
    assert time.monotonic() - started < 5


@pytest.mark.process
def test_nonzero_exit_and_timeout_are_normal_encoder_errors() -> None:
    with pytest.raises(EncoderError, match="code 7: deliberate"):
        run_process(
            (
                sys.executable,
                "-c",
                "import sys; sys.stderr.write('deliberate'); sys.exit(7)",
            ),
            CancellationToken(),
        )
    with pytest.raises(EncoderError, match="time limit"):
        run_process(
            (sys.executable, "-c", "import time; time.sleep(30)"),
            CancellationToken(),
            timeout=0.1,
        )


@pytest.mark.process
def test_cancellation_terminates_encoder_and_its_child(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    # The ID is renamed into place, so the file exists only once it is complete:
    # cancellation starts as soon as it appears.
    code = (
        "import subprocess,sys,time; from pathlib import Path; "
        "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
        "path=Path(sys.argv[1]); written=path.with_suffix('.tmp'); "
        "written.write_text(str(child.pid)); written.replace(path); time.sleep(60)"
    )
    token = CancellationToken()

    def cancel_after_spawn() -> None:
        deadline = time.monotonic() + 10
        while not pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        token.cancel()

    canceller = Thread(target=cancel_after_spawn)
    canceller.start()
    try:
        with pytest.raises(JobCancelled):
            run_process((sys.executable, "-c", code, str(pidfile)), token)
    finally:
        canceller.join(timeout=11)
    child = int(pidfile.read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            if psutil.Process(child).status() == psutil.STATUS_ZOMBIE:
                return
        except psutil.NoSuchProcess:
            return
        time.sleep(0.01)
    pytest.fail(f"Encoder child {child} is still running after cancellation")


def test_windows_job_layout_uses_windows_widths_on_all_64_bit_hosts() -> None:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(_BasicLimits) == 64
        assert _BasicLimits.flags.offset == 16
        assert _BasicLimits.affinity.offset == 48
        assert ctypes.sizeof(_ExtendedLimits) == 144
