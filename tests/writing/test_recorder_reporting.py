"""Recorder messages reach the report; cancellation and features are truthful."""

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from support.writing import wave_file

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.cd_text import uppercase_cd_text
from openaudiocopy.core.writing.devices import (
    RecorderFailure,
    WriteOptions,
    WriteProgress,
    WriteStage,
    check_media,
)
from openaudiocopy.core.writing.model import plan_disc
from openaudiocopy.demo.writing import (
    CONDITIONS,
    FEATURES_UNDETERMINED,
    LATE_CANCEL,
    SPEED_REFUSED,
    VirtualWriter,
)
from openaudiocopy.devices.writing.protocol import run_helper


def recorder(root: Path, condition: str = CONDITIONS[0]) -> VirtualWriter:
    backend = VirtualWriter(root / "recorder")
    backend.insert(condition, CancellationToken())
    return backend


def service_for(backend: VirtualWriter, root: Path) -> WritingService:
    return WritingService(backend, root / "jobs", backend.load, backend.reserve)


def test_failed_write_saves_the_recorders_own_messages(tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    wave_file(path, 300 * 588)
    cancel = CancellationToken()
    backend = recorder(tmp_path, CONDITIONS[2])

    result = service_for(backend, tmp_path).write(
        open_files((path,), cancel),
        backend.media,
        WriteOptions(),
        cancel,
        lambda _: None,
    )
    assert not result.written and result.status == "Failed"
    assert result.error == "Virtual recorder write failed"

    assert result.report is not None
    saved = json.loads(result.report.read_text())
    assert any("Medium error" in line for line in saved["recorder_diagnostics"])


def test_successful_write_keeps_recorder_messages_out_of_the_warnings(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audio.wav"
    wave_file(path, 300 * 588)
    cancel = CancellationToken()
    backend = recorder(tmp_path)

    result = service_for(backend, tmp_path).write(
        open_files((path,), cancel),
        backend.media,
        WriteOptions(),
        cancel,
        lambda _: None,
    )
    assert result.verification_status == "Matched"
    assert not result.warnings

    assert result.report is not None
    saved = json.loads(result.report.read_text())
    assert saved["recorder_diagnostics"] == [
        "NOTE virtual: writing session 1, 450 sectors"
    ]


def test_refused_speed_is_reported_without_stopping_the_burn(tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    wave_file(path, 300 * 588)
    cancel = CancellationToken()
    backend = recorder(tmp_path, SPEED_REFUSED)

    result = service_for(backend, tmp_path).write(
        open_files((path,), cancel),
        backend.media,
        WriteOptions(speed_kbps=706),
        cancel,
        lambda _: None,
    )
    assert result.written and result.verification_status == "Matched"
    assert any("did not accept the writing speed" in w for w in result.warnings)

    assert result.report is not None
    saved = json.loads(result.report.read_text())
    assert any("SET CD SPEED" in line for line in saved["recorder_diagnostics"])


def test_cancel_while_the_disc_is_closing_reports_a_written_disc(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audio.wav"
    wave_file(path, 300 * 588)
    cancel = CancellationToken()
    backend = recorder(tmp_path)

    def progress(value: WriteProgress) -> None:
        if value.stage == WriteStage.FINALIZING:
            cancel.cancel()

    result = service_for(backend, tmp_path).write(
        open_files((path,), CancellationToken()),
        backend.media,
        WriteOptions(),
        cancel,
        progress,
    )

    # All audio was written, so the disc exists: it is not called cancelled.
    assert result.written and result.status == "Written"
    assert LATE_CANCEL in result.warnings
    assert result.verification_status == "Cancelled"
    assert result.completion_status == "Not requested"
    assert backend.path.exists() and not backend.media.blank


def test_cancel_during_erase_reports_the_erase_that_completed(tmp_path: Path) -> None:
    path = tmp_path / "audio.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    backend = recorder(tmp_path)
    service = service_for(backend, tmp_path)
    service.write(
        open_files((path,), token),
        backend.media,
        WriteOptions(),
        token,
        lambda _: None,
    )
    assert not backend.media.blank

    cancel = CancellationToken()

    def progress(value: WriteProgress) -> None:
        if value.stage == WriteStage.ERASING:
            cancel.cancel()

    # An erase cannot be interrupted; it returns normally, without JobCancelled.
    service.erase(backend.media, cancel, progress, quick=False)
    assert backend.media.blank and not backend.path.exists()


def test_undetermined_features_are_attempted_and_absent_ones_refused(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audio.wav"
    wave_file(path, 300 * 588)
    cancel = CancellationToken()
    opened = open_files((path,), cancel)
    project = replace(opened.project, title="Album", catalog="0123456789012")
    opened = replace(opened, project=project)
    backend = recorder(tmp_path, FEATURES_UNDETERMINED)
    capabilities = backend.media.capabilities
    assert capabilities.cd_text is None and capabilities.codes is None

    absent = replace(backend.media, capabilities=replace(capabilities, cd_text=False))
    with pytest.raises(ValueError, match="CD-Text"):
        check_media(absent, plan_disc(project), WriteOptions())

    # Test writing is different: it runs only where the recorder reports it.
    unanswered = replace(
        backend.media, capabilities=replace(capabilities, simulation=None)
    )
    with pytest.raises(ValueError, match="simulate"):
        check_media(unanswered, plan_disc(project), WriteOptions(simulate=True))

    result = service_for(backend, tmp_path).write(
        opened, backend.media, WriteOptions(), cancel, lambda _: None
    )
    assert result.written and result.verification_status == "Matched"


def scripted_helper(root: Path, events: list[dict[str, object]], code: int) -> Path:
    helper = root / "helper.py"
    lines = "".join(f"print({json.dumps(event)!r}, flush=True)\n" for event in events)
    helper.write_text(f"import sys\n{lines}sys.exit({code})\n")
    return helper


def launch_python(monkeypatch: pytest.MonkeyPatch, helper: Path) -> None:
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
        return original(
            [sys.executable, str(helper)],
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            pass_fds=pass_fds,
            creationflags=creationflags,
            start_new_session=start_new_session,
        )

    monkeypatch.setattr(subprocess, "Popen", launch)


@pytest.mark.process
def test_indeterminate_progress_and_diagnostics_do_not_stop_the_recorder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = scripted_helper(
        tmp_path,
        [
            # A position the backend cannot measure, as macOS may report it.
            {
                "event": "progress",
                "stage": "Writing",
                "completed": -10000,
                "total": 10000,
            },
            {
                "event": "diagnostic",
                "severity": "DEBUG",
                "code": "0x0002010f",
                "message": "SCSI error condition on command BBh SET CD SPEED",
            },
            {
                "event": "progress",
                "stage": "Writing",
                "completed": 5,
                "total": 10,
                "buffer": 87,
            },
            {"event": "result", "value": {"complete": True}},
        ],
        code=0,
    )
    launch_python(monkeypatch, helper)
    seen: list[WriteProgress] = []
    diagnostics: list[str] = []

    result = run_helper(
        {"command": "write"},
        CancellationToken(),
        seen.append,
        executable=helper,
        diagnostic=diagnostics.append,
    )
    assert result == {"complete": True}
    assert seen == [
        WriteProgress(WriteStage.WRITING, 0, 0, None),
        WriteProgress(WriteStage.WRITING, 5, 10, None, buffer=87),
    ]
    assert diagnostics == [
        "DEBUG 0x0002010f: SCSI error condition on command BBh SET CD SPEED"
    ]


@pytest.mark.process
def test_helper_failure_carries_its_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper = scripted_helper(
        tmp_path,
        [
            {
                "event": "diagnostic",
                "severity": "FATAL",
                "code": "0x0002010b",
                "message": "Burn run failed",
            },
            {"event": "error", "message": "The recorder did not complete writing"},
        ],
        code=1,
    )
    launch_python(monkeypatch, helper)

    with pytest.raises(RecorderFailure, match="did not complete writing") as raised:
        run_helper(
            {"command": "write"},
            CancellationToken(),
            lambda _: None,
            executable=helper,
        )
    assert raised.value.diagnostics == ("FATAL 0x0002010b: Burn run failed",)


def test_cd_text_uppercase_stays_within_latin_1() -> None:
    assert uppercase_cd_text("Mañana élan") == "MAÑANA ÉLAN"

    # Unicode uppercase of these letters leaves ISO-8859-1 or changes length.
    assert uppercase_cd_text("straße ÿ µ") == "STRAßE ÿ µ"
    assert uppercase_cd_text("straße ÿ µ").encode("latin-1")
