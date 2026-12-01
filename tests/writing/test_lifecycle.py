import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from support.writing import wave_file

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.application.writing.storage import load_project, save_project
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.writing.devices import (
    RecorderFailure,
    WriteOptions,
    WriteProgress,
)
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.devices.writing.protocol import run_helper


def test_cleanup_error_keeps_written_and_verified_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "source.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)

    def fail(path: Path) -> None:
        raise OSError("Injected cleanup failure")

    monkeypatch.setattr(
        "openaudiocopy.application.writing.prepare.shutil",
        SimpleNamespace(rmtree=fail, disk_usage=shutil.disk_usage),
    )
    result = service.write(
        open_files((path,), token), backend.media, WriteOptions(), token, lambda _: None
    )
    assert result.written and result.verification_status == "Matched"
    assert len(result.warnings) == 1 and "cleanup failure" in result.warnings[0]
    assert result.report is not None
    assert json.loads(result.report.read_text())["result"]["written"]


def test_project_roundtrip_and_changed_input_rejection(tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    wave_file(source, 300 * 588)
    token = CancellationToken()
    opened = open_files((source, source), token)
    target = tmp_path / "disc.oacdisc"
    save_project(opened, target, token)
    assert load_project(target, token).project == opened.project
    wave_file(source, 301 * 588)
    with pytest.raises(ValueError, match="changed"):
        load_project(target, token)


def launch_script(
    monkeypatch: pytest.MonkeyPatch, helper: Path, *arguments: Path
) -> None:
    original = subprocess.Popen

    def launch(
        args: list[str],
        *,
        stdin: int,
        stdout: int,
        stderr: int,
        pass_fds: tuple[int, ...],
        creationflags: int,
        start_new_session: bool,
    ) -> subprocess.Popen[bytes]:
        # The recorder must not share the terminal's foreground process group.
        assert start_new_session == (sys.platform != "win32")
        return original(
            [sys.executable, str(helper), *map(str, arguments)],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            pass_fds=pass_fds,
            creationflags=creationflags,
            start_new_session=start_new_session,
        )

    monkeypatch.setattr(subprocess, "Popen", launch)


# The scripted recorder reports progress, then listens for a cancellation for
# half a second before it finishes and records which of the two happened.
LISTENING_RECORDER = (
    "import json, sys, threading, time\n"
    "from pathlib import Path\n"
    "lines = []\n"
    "threading.Thread(\n"
    "    target=lambda: lines.append(sys.stdin.readline()), daemon=True\n"
    ").start()\n"
    "{events}"
    "time.sleep(0.5)\n"
    "if lines and lines[0].strip() == 'cancel':\n"
    "    Path(sys.argv[1]).write_text('cancelled')\n"
    "    print(json.dumps({{'event': 'cancelled'}}), flush=True)\n"
    "    sys.exit(2)\n"
    "Path(sys.argv[1]).write_text('finished')\n"
    "value = {{'complete': True}}\n"
    "print(json.dumps({{'event': 'result', 'value': value}}), flush=True)\n"
)


def listening_recorder(root: Path, *lines: str) -> Path:
    events = "".join(f"print({line!r}, flush=True)\n" for line in lines)
    helper = root / "helper.py"
    helper.write_text(LISTENING_RECORDER.format(events=events))
    return helper


PROGRESS = json.dumps({"event": "progress", "stage": "Writing"})


@pytest.mark.process
def test_failing_progress_observer_does_not_cancel_the_burn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    helper = listening_recorder(tmp_path, PROGRESS, PROGRESS)
    marker = tmp_path / "outcome"
    launch_script(monkeypatch, helper, marker)
    shown: list[WriteProgress] = []
    warnings: list[str] = []

    def failed(value: WriteProgress) -> None:
        shown.append(value)
        raise RuntimeError("UI observer failed")

    result = run_helper(
        {"command": "write"},
        CancellationToken(),
        failed,
        executable=helper,
        warning=warnings.append,
    )
    assert result == {"complete": True}
    assert marker.read_text() == "finished"

    # Every later event still reaches the observer; the failure is logged once
    # and reported beside the completed burn.
    assert len(shown) == 2
    assert warnings == ["Recorder progress could not be shown: UI observer failed"]
    assert [record.levelname for record in caplog.records] == ["ERROR"]


@pytest.mark.process
def test_untrusted_message_does_not_cancel_the_burn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = listening_recorder(tmp_path, PROGRESS, "not a recorder event")
    marker = tmp_path / "outcome"
    launch_script(monkeypatch, helper, marker)

    def failed(_: WriteProgress) -> None:
        raise RuntimeError("UI observer failed")

    with pytest.raises(RecorderFailure) as raised:
        run_helper({"command": "write"}, CancellationToken(), failed, executable=helper)

    # The recorder finished on its own; only its messages were not trusted.
    assert marker.read_text() == "finished"
    assert raised.value.__notes__ == ["A recorder observer failed: UI observer failed"]


@pytest.mark.process
def test_user_cancellation_still_reaches_the_recorder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = listening_recorder(tmp_path, PROGRESS)
    marker = tmp_path / "outcome"
    launch_script(monkeypatch, helper, marker)
    cancel = CancellationToken()

    with pytest.raises(JobCancelled):
        run_helper(
            {"command": "write"},
            cancel,
            lambda _: cancel.cancel(),
            executable=helper,
        )
    assert marker.read_text() == "cancelled"


@pytest.mark.process
def test_helper_exit_before_cancellation_keeps_its_reported_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "helper.py"
    # The input pipe is gone before the error arrives; closing it afterwards
    # must not hide the error the recorder reported.
    helper.write_text(
        "import os,sys,json\nos.close(0)\n"
        "print(json.dumps({'event':'error','message':'Injected failure'}),flush=True)\n"
        "sys.exit(1)\n"
    )
    launch_script(monkeypatch, helper)

    with pytest.raises(ValueError, match="Injected failure"):
        run_helper(
            {"command": "validate"},
            CancellationToken(),
            lambda _: None,
            executable=helper,
        )
