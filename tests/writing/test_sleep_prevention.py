"""Sleep is held off for exactly a burn's recorder; no real inhibitor is taken."""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from support.writing import wave_file

from openaudiocopy.application.writing.prepare import prepare_disc
from openaudiocopy.application.writing.project import open_files
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import (
    Recorder,
    WritableMedia,
    WriteCapabilities,
    WriteOptions,
)
from openaudiocopy.devices.writing import native, sleep_prevention
from openaudiocopy.devices.writing.protocol import run_helper
from openaudiocopy.devices.writing.sleep_prevention import (
    CAFFEINATE,
    LOGIND_INHIBIT,
    CaffeinateSleepAssertion,
    LogindSleepInhibitor,
)


class FakeInhibitorProcess:
    """Stands in for systemd-inhibit or caffeinate; records how it was used."""

    def __init__(self, returncode: int = 0, stderr: bytes = b"") -> None:
        self.returncode = returncode
        self.stderr_bytes = stderr
        self.launches: list[tuple[tuple[str, ...], dict[str, object]]] = []
        self.waited = False
        self.killed = False
        self.timeout = False

    def __call__(
        self, args: tuple[str, ...], **options: object
    ) -> FakeInhibitorProcess:
        self.launches.append((tuple(args), options))
        return self

    def __enter__(self) -> FakeInhibitorProcess:
        return self

    def __exit__(self, *_: object) -> None:
        pass

    @property
    def stderr(self) -> FakeInhibitorProcess:
        return self

    def read(self, limit: int) -> bytes:
        return self.stderr_bytes[:limit]

    def wait(self, timeout: float | None = None) -> int:
        if self.timeout and not self.killed:
            assert timeout is not None
            raise subprocess.TimeoutExpired("inhibitor", timeout)
        self.waited = True
        return self.returncode

    def kill(self) -> None:
        self.killed = True


def closed(descriptor: int) -> bool:
    try:
        os.fstat(descriptor)
    except OSError:
        return True
    return False


def test_logind_lock_passes_to_the_recorder_and_ends_with_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeInhibitorProcess()
    monkeypatch.setattr(sleep_prevention.subprocess, "Popen", process)
    warnings: list[str] = []
    inhibitor = LogindSleepInhibitor(warnings.append)

    inherited = inhibitor.start()
    ((args, options),) = process.launches
    assert args == LOGIND_INHIBIT
    assert "--what=sleep:idle" in args and "--mode=block" in args
    assert options["start_new_session"] is True
    assert len(inherited) == 1 and not closed(inherited[0])

    # From here only the recorder holds the inhibitor's input open.
    inhibitor.attach(recorder_pid=4321)
    assert closed(inherited[0])

    inhibitor.release(recorder_running=False)
    assert process.waited and not warnings


def test_refused_logind_lock_is_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    process = FakeInhibitorProcess(
        returncode=1, stderr=b"Failed to inhibit: Access denied\n"
    )
    monkeypatch.setattr(sleep_prevention.subprocess, "Popen", process)
    warnings: list[str] = []
    inhibitor = LogindSleepInhibitor(warnings.append)
    inhibitor.start()
    inhibitor.attach(recorder_pid=4321)

    inhibitor.release(recorder_running=False)
    assert warnings == [
        "System sleep was not prevented during writing: "
        "Failed to inhibit: Access denied"
    ]


def test_missing_systemd_inhibit_is_a_warning_and_leaks_no_pipe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipes: list[tuple[int, int]] = []
    original_pipe = os.pipe

    def pipe() -> tuple[int, int]:
        pipes.append(original_pipe())
        return pipes[-1]

    def missing(*_: object, **__: object) -> None:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(sleep_prevention.os, "pipe", pipe)
    monkeypatch.setattr(sleep_prevention.subprocess, "Popen", missing)
    warnings: list[str] = []
    inhibitor = LogindSleepInhibitor(warnings.append)

    assert inhibitor.start() == ()
    inhibitor.attach(recorder_pid=4321)
    inhibitor.release(recorder_running=False)
    assert all(closed(end) for end in pipes[0])
    assert warnings == [
        "System sleep was not prevented during writing: "
        "systemd-inhibit could not be started (No such file or directory)"
    ]


def test_lock_stays_with_a_recorder_that_is_still_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeInhibitorProcess(returncode=1)
    monkeypatch.setattr(sleep_prevention.subprocess, "Popen", process)
    warnings: list[str] = []
    inhibitor = LogindSleepInhibitor(warnings.append)
    inherited = inhibitor.start()

    # An exception left the parent while the recorder still burns.
    inhibitor.release(recorder_running=True)
    assert closed(inherited[0])
    assert not process.waited and not process.killed and not warnings


def test_inhibitor_that_outlives_its_recorder_is_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeInhibitorProcess()
    process.timeout = True
    monkeypatch.setattr(sleep_prevention.subprocess, "Popen", process)
    monkeypatch.setattr(sleep_prevention, "SETTLE_SECONDS", 0.01)
    warnings: list[str] = []
    inhibitor = LogindSleepInhibitor(warnings.append)
    inhibitor.start()
    inhibitor.attach(recorder_pid=4321)

    inhibitor.release(recorder_running=False)
    assert process.killed and not warnings


def test_caffeinate_waits_for_the_recorder_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = FakeInhibitorProcess()
    monkeypatch.setattr(sleep_prevention.subprocess, "Popen", process)
    warnings: list[str] = []
    assertion = CaffeinateSleepAssertion(warnings.append)

    assert assertion.start() == ()
    assert not process.launches
    assertion.attach(recorder_pid=4321)
    ((args, options),) = process.launches
    assert args == (*CAFFEINATE, "4321")
    assert options["start_new_session"] is True

    assertion.release(recorder_running=False)
    assert process.waited and not warnings


def test_failed_caffeinate_is_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    process = FakeInhibitorProcess(returncode=1)
    monkeypatch.setattr(sleep_prevention.subprocess, "Popen", process)
    warnings: list[str] = []
    assertion = CaffeinateSleepAssertion(warnings.append)
    assertion.attach(recorder_pid=4321)

    assertion.release(recorder_running=False)
    assert warnings == [
        "System sleep was not prevented during writing: caffeinate ended with 1"
    ]


def executable_script(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.mark.process
@pytest.mark.skipif(sys.platform != "linux", reason="the logind path is Linux's")
def test_inhibitor_input_is_held_by_the_recorder_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    released = tmp_path / "released"

    # In place of systemd-inhibit: holds until its input ends, then says so.
    monkeypatch.setattr(
        sleep_prevention,
        "LOGIND_INHIBIT",
        (
            sys.executable,
            "-c",
            "import pathlib, sys\n"
            "sys.stdin.buffer.read()\n"
            "pathlib.Path(sys.argv[1]).write_text('released')\n",
            str(released),
        ),
    )

    # The recorder first checks that the lock holds while it runs. It then
    # closes every descriptor it inherited beyond its pipes: if the parent no
    # longer holds the input, that alone ends the lock.
    helper = executable_script(
        tmp_path / "helper.py",
        "import json, os, time\n"
        "from pathlib import Path\n"
        f"released = Path({str(released)!r})\n"
        "print(json.dumps({'event': 'progress', 'stage': 'Writing'}), flush=True)\n"
        "time.sleep(0.3)\n"
        "held = not released.exists()\n"
        "os.closerange(3, 4096)\n"
        "deadline = time.monotonic() + 5\n"
        "while not released.exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.01)\n"
        "value = {'held': held, 'released': released.exists()}\n"
        "print(json.dumps({'event': 'result', 'value': value}), flush=True)\n",
    )
    warnings: list[str] = []

    result = run_helper(
        {"command": "write"},
        CancellationToken(),
        lambda _: None,
        executable=helper,
        warning=warnings.append,
        prevent_sleep=True,
    )
    assert result == {"held": True, "released": True}
    assert not warnings


@pytest.mark.process
@pytest.mark.skipif(sys.platform != "linux", reason="the logind path is Linux's")
def test_refused_inhibitor_does_not_stop_the_burn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        sleep_prevention,
        "LOGIND_INHIBIT",
        (
            sys.executable,
            "-c",
            "import sys\n"
            "sys.stderr.write('Failed to inhibit: Access denied\\n')\n"
            "sys.exit(1)\n",
        ),
    )
    helper = executable_script(
        tmp_path / "helper.py",
        "import json\n"
        "value = {'complete': True}\n"
        "print(json.dumps({'event': 'result', 'value': value}), flush=True)\n",
    )
    warnings: list[str] = []

    result = run_helper(
        {"command": "write"},
        CancellationToken(),
        lambda _: None,
        executable=helper,
        warning=warnings.append,
        prevent_sleep=True,
    )
    assert result == {"complete": True}
    assert warnings == [
        "System sleep was not prevented during writing: "
        "Failed to inhibit: Access denied"
    ]


@pytest.mark.parametrize("simulate", [False, True])
def test_only_a_real_burn_prevents_sleep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, simulate: bool
) -> None:
    path = tmp_path / "audio.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    media = WritableMedia(
        recorder=Recorder("fixture", "Fixture recorder"),
        generation="1",
        kind="CD-R",
        blank=True,
        erasable=False,
        capacity=360000,
        speeds=(),
        capabilities=WriteCapabilities(
            cd_text=True,
            codes=True,
            indices=True,
            recorded_pregaps=True,
            negative_prefix=False,
            simulation=True,
            capacity_test=False,
        ),
    )
    requests: list[dict[str, object]] = []

    def helper(request: object, *_: object, **options: object) -> object:
        requests.append(options)
        return {"complete": True, "generation": "1"}

    monkeypatch.setattr(native, "run_helper", helper)
    monkeypatch.setattr(native.NativeWriter, "validate", lambda *_: None)

    with prepare_disc(
        open_files((path,), token), token, lambda _: None, directory=tmp_path
    ) as disc:
        native.NativeWriter().write(
            media, disc, WriteOptions(simulate=simulate), token, lambda _: None
        )
    (options,) = requests
    assert options["prevent_sleep"] is (not simulate)
