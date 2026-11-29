import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.application.writing.storage import load_project, save_project
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import WriteOptions, WriteProgress
from openaudiocopy.demo.writing import VirtualWriter
from openaudiocopy.devices.writing.protocol import run_helper

from .test_preparation import wave_file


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


def test_progress_callback_failure_waits_for_helper_to_settle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "helper.py"
    marker = tmp_path / "settled"
    helper.write_text(
        "import sys,json\nfrom pathlib import Path\n"
        "print(json.dumps({'event':'progress','stage':'Writing'}),flush=True)\n"
        "assert sys.stdin.readline().strip()=='cancel'\n"
        "Path(sys.argv[1]).write_text('settled')\n"
        "print(json.dumps({'event':'cancelled'}),flush=True)\nsys.exit(2)\n"
    )
    original = subprocess.Popen

    def launch(
        args: list[str], *, stdin: int, stdout: int, stderr: int, creationflags: int
    ) -> subprocess.Popen[bytes]:
        return original(
            [sys.executable, str(helper), str(marker)],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            creationflags=creationflags,
        )

    monkeypatch.setattr(subprocess, "Popen", launch)

    def failed(_: WriteProgress) -> None:
        raise RuntimeError("UI observer failed")

    with pytest.raises(ValueError, match="UI observer failed"):
        run_helper({"command": "write"}, CancellationToken(), failed, executable=helper)
    assert marker.read_text() == "settled"


def test_helper_exit_before_cancellation_keeps_its_reported_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = tmp_path / "helper.py"
    # The input pipe is gone before the error arrives, so the cancellation the
    # parent sends in response can never be delivered.
    helper.write_text(
        "import os,sys,json\nos.close(0)\n"
        "print(json.dumps({'event':'error','message':'Injected failure'}),flush=True)\n"
        "sys.exit(1)\n"
    )
    original = subprocess.Popen

    def launch(
        args: list[str], *, stdin: int, stdout: int, stderr: int, creationflags: int
    ) -> subprocess.Popen[bytes]:
        return original(
            [sys.executable, str(helper)],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            creationflags=creationflags,
        )

    monkeypatch.setattr(subprocess, "Popen", launch)

    with pytest.raises(ValueError, match="Injected failure"):
        run_helper(
            {"command": "validate"},
            CancellationToken(),
            lambda _: None,
            executable=helper,
        )
