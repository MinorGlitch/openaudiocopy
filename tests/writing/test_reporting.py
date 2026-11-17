import json
from pathlib import Path

import pytest

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WriteResult, WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive
from openaudiocopy.core.writing.devices import WriteOptions, WriteProgress, WriteStage
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter

from .test_preparation import wave_file


@pytest.mark.parametrize("persistent_failure", [False, True])
@pytest.mark.parametrize("outcome", ["Matched", "Mismatched", "Cancelled", "Failed"])
def test_post_write_report_failure_preserves_readback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    persistent_failure: bool,
    outcome: str,
) -> None:
    source = tmp_path / "source.wav"
    wave_file(source, 300 * 588)
    token = CancellationToken()
    opened = open_files((source,), token)
    backend = VirtualWriter(tmp_path / "recorder")
    if outcome == "Mismatched":
        backend.insert(CONDITIONS[1], token)

    root = tmp_path / "jobs"
    references: list[Path] = []

    def load(identifier: str, cancel: CancellationToken) -> AudioDrive:
        references.extend((root / "working").rglob("disc.pcm"))
        assert len(references) == 1
        assert references[0].stat().st_size == 450 * 2352
        if outcome == "Failed":
            raise ValueError("Injected read-back failure")
        return backend.load(identifier, cancel)

    service = WritingService(backend, root, load, backend.reserve)
    save = service._save
    failed_saves = 0

    def save_report(
        path: Path, result: WriteResult, details: dict[str, object]
    ) -> None:
        nonlocal failed_saves
        if result.written and (persistent_failure or failed_saves == 0):
            failed_saves += 1
            raise OSError("Injected report-saving failure")
        save(path, result, details)

    monkeypatch.setattr(service, "_save", save_report)

    def progress(value: WriteProgress) -> None:
        if outcome == "Cancelled" and value.stage == WriteStage.VERIFYING:
            token.cancel()

    result = service.write(opened, backend.media, WriteOptions(), token, progress)

    assert result.written and result.status == "Written"
    assert result.verification_status == outcome
    assert result.error == ("Injected read-back failure" if outcome == "Failed" else "")
    assert result.warnings == (
        "Could not update writing report: Injected report-saving failure",
    )
    assert failed_saves == (2 if persistent_failure else 1)
    assert references and not references[0].exists()
    assert backend.path.exists()
    if outcome in ("Matched", "Mismatched"):
        assert result.verification is not None
        assert result.verification.matched == (outcome == "Matched")
        expected_mismatches = 1 if outcome == "Mismatched" else 0
        assert result.verification.comparison.mismatched_frames == expected_mismatches
    else:
        assert result.verification is None

    if not persistent_failure:
        assert result.report is not None
        saved = json.loads(result.report.read_text())["result"]
        assert saved["written"]
        assert saved["verification_status"] == outcome
        assert saved["warnings"] == list(result.warnings)
        assert saved["error"] == result.error


@pytest.mark.parametrize("failed_status", ["Preparing", "Writing"])
def test_report_storage_failure_before_burning_still_stops_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed_status: str,
) -> None:
    source = tmp_path / "source.wav"
    wave_file(source, 300 * 588)
    token = CancellationToken()
    opened = open_files((source,), token)
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    save = service._save

    def save_report(
        path: Path, result: WriteResult, details: dict[str, object]
    ) -> None:
        if result.status == failed_status:
            raise OSError("Injected report-saving failure")
        save(path, result, details)

    monkeypatch.setattr(service, "_save", save_report)
    if failed_status == "Preparing":
        with pytest.raises(OSError, match="report-saving failure"):
            service.write(opened, backend.media, WriteOptions(), token, lambda _: None)
    else:
        result = service.write(
            opened, backend.media, WriteOptions(), token, lambda _: None
        )
        assert result.status == "Failed" and not result.written
        assert result.error == "Injected report-saving failure"

    assert backend.media.blank and not backend.path.exists()
