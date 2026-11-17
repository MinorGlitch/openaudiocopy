import json
from pathlib import Path

import pytest

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, DeviceError, DeviceErrorCode
from openaudiocopy.core.writing.devices import (
    WriteCompletionAction,
    WriteOptions,
    WriteProgress,
    WriteStage,
)
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter

from .test_preparation import wave_file


@pytest.mark.parametrize("action", tuple(WriteCompletionAction))
@pytest.mark.parametrize("verify", [True, False])
def test_completion_follows_requested_verification(
    tmp_path: Path, action: WriteCompletionAction, verify: bool
) -> None:
    token = CancellationToken()
    source = tmp_path / "audio.wav"
    wave_file(source, 300 * 588)
    backend = VirtualWriter(tmp_path / "recorder")
    stages: list[WriteStage] = []
    calls = []

    def finish(
        identifier: str,
        generation: str,
        selected: WriteCompletionAction,
        cancel: CancellationToken,
    ) -> None:
        calls.append(selected)
        assert generation == backend.media.generation
        assert (WriteStage.VERIFYING in stages) == verify
        assert not tuple((tmp_path / "jobs" / "working").iterdir())
        backend.finish(identifier, generation, selected, cancel)

    service = WritingService(
        backend, tmp_path / "jobs", backend.load, backend.reserve, finish_disc=finish
    )
    result = service.write(
        open_files((source,), token),
        backend.media,
        WriteOptions(verify=verify, completion=action),
        token,
        lambda value: stages.append(value.stage),
    )
    assert result.written and not result.error and not result.warnings
    assert result.verification_status == ("Matched" if verify else "Not requested")
    assert backend.tray_open == (action == WriteCompletionAction.EJECT)
    assert calls == ([] if action == WriteCompletionAction.LEAVE else [action])
    assert (
        result.completion_status
        == {
            WriteCompletionAction.LEAVE: "Left loaded",
            WriteCompletionAction.EJECT: "Ejected",
            WriteCompletionAction.RELOAD: "Reloaded",
        }[action]
    )
    assert result.report is not None
    report = json.loads(result.report.read_text())
    assert report["result"]["completion_status"] == result.completion_status
    assert report["options"]["completion"] == action.value
    if action != WriteCompletionAction.EJECT:
        assert backend.load(backend.recorder.identifier, token).layout.lead_out == 300
    else:
        backend.close_tray(backend.recorder.identifier, token)
        assert backend.load(backend.recorder.identifier, token).layout.lead_out == 300


@pytest.mark.parametrize(
    "failure", ["write", "cancel-write", "cancel-verify", "verify", "simulate"]
)
def test_incomplete_jobs_never_move_tray(tmp_path: Path, failure: str) -> None:
    token = CancellationToken()
    source = tmp_path / "audio.wav"
    wave_file(source, 300 * 588)
    backend = VirtualWriter(tmp_path / "recorder")
    if failure == "write":
        backend.insert(CONDITIONS[2], token)
    calls = []

    def load(identifier: str, cancel: CancellationToken) -> AudioDrive:
        if failure == "verify":
            raise ValueError("Read-back unavailable")
        return backend.load(identifier, cancel)

    service = WritingService(
        backend,
        tmp_path / "jobs",
        load,
        backend.reserve,
        finish_disc=lambda *args: calls.append(args),
    )

    def progress(value: WriteProgress) -> None:
        if (failure == "cancel-write" and value.stage == WriteStage.WRITING) or (
            failure == "cancel-verify" and value.stage == WriteStage.VERIFYING
        ):
            token.cancel()

    result = service.write(
        open_files((source,), token),
        backend.media,
        WriteOptions(
            completion=WriteCompletionAction.EJECT, simulate=failure == "simulate"
        ),
        token,
        progress,
    )
    assert not calls and not backend.tray_open
    assert result.completion_status == "Not requested"
    assert result.written == (failure in ("cancel-verify", "verify"))


@pytest.mark.parametrize("failure", ["tray", "replacement"])
def test_tray_failure_preserves_written_audio_and_verification(
    tmp_path: Path, failure: str
) -> None:
    token = CancellationToken()
    source = tmp_path / "audio.wav"
    wave_file(source, 300 * 588)
    backend = VirtualWriter(tmp_path / "recorder")
    calls = []

    def finish(
        identifier: str,
        generation: str,
        action: WriteCompletionAction,
        cancel: CancellationToken,
    ) -> None:
        calls.append(action)
        if failure == "tray":
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "No tray motor")
        if failure == "replacement":
            backend.insert(CONDITIONS[0], cancel)
        backend.finish(identifier, generation, action, cancel)

    service = WritingService(
        backend, tmp_path / "jobs", backend.load, backend.reserve, finish_disc=finish
    )
    result = service.write(
        open_files((source,), token),
        backend.media,
        WriteOptions(completion=WriteCompletionAction.EJECT),
        token,
        lambda _: None,
    )
    assert result.written and result.status == "Written" and not result.error
    assert result.verification_status == "Matched"
    assert result.completion_status == "Failed"
    assert len(result.warnings) == 1
    assert result.warnings[0].startswith("Could not eject the written disc:")
    assert not backend.tray_open
    assert calls == [WriteCompletionAction.EJECT]
    assert result.report is not None
    saved = json.loads(result.report.read_text())["result"]
    assert saved["verification_status"] == "Matched"
    assert saved["warnings"] == list(result.warnings)


def test_report_failure_does_not_skip_requested_tray_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = CancellationToken()
    source = tmp_path / "audio.wav"
    wave_file(source, 300 * 588)
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(
        backend,
        tmp_path / "jobs",
        backend.load,
        backend.reserve,
        finish_disc=backend.finish,
    )
    save = service._save

    def save_report(
        path: Path, result: WriteResult, details: dict[str, object]
    ) -> None:
        if result.written:
            raise OSError("Report disk unavailable")
        save(path, result, details)

    monkeypatch.setattr(service, "_save", save_report)
    result = service.write(
        open_files((source,), token),
        backend.media,
        WriteOptions(completion=WriteCompletionAction.EJECT),
        token,
        lambda _: None,
    )
    assert result.written and result.verification_status == "Matched"
    assert result.completion_status == "Ejected" and backend.tray_open
    assert result.warnings == (
        "Could not update writing report: Report disk unavailable",
    )
