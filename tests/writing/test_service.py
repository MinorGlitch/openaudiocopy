import json
from dataclasses import replace
from pathlib import Path

from support.writing import wave_file

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.writing.devices import WriteOptions, WriteProgress, WriteStage
from openaudiocopy.demo.writing import CONDITIONS, VirtualWriter


def test_virtual_write_verify_erase_and_simulate(tmp_path: Path) -> None:
    path = tmp_path / "one.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    opened = open_files((path,), token)
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    media = service.inspect(backend.recorder, token)
    simulated = service.write(
        opened, media, WriteOptions(simulate=True), token, lambda _: None
    )
    assert simulated.simulated and not simulated.written
    assert not backend.path.exists()
    result = service.write(opened, media, WriteOptions(), token, lambda _: None)
    assert result.written and result.verification is not None
    assert result.verification.matched
    assert result.verification_status == "Matched"
    assert result.report is not None
    report = json.loads(result.report.read_text())
    assert report["result"]["written"] is True
    # Only a CD copy has a source read to report.
    assert "copy_source" not in report
    assert not tuple((tmp_path / "jobs" / "working").iterdir())
    stale = service.write(opened, media, WriteOptions(), token, lambda _: None)
    assert not stale.written and "changed" in stale.error
    service.erase(
        service.inspect(backend.recorder, token), token, lambda _: None, quick=False
    )
    assert backend.media.blank and not backend.path.exists()


def test_mismatch_is_not_successful_verification(tmp_path: Path) -> None:
    path = tmp_path / "one.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    backend.insert(CONDITIONS[1], token)
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    result = service.write(
        open_files((path,), token), backend.media, WriteOptions(), token, lambda _: None
    )
    assert result.written
    assert result.verification_status == "Mismatched"
    assert result.verification is not None
    assert result.verification.comparison.mismatched_frames == 1


def test_cancelled_verification_preserves_finished_write(tmp_path: Path) -> None:
    path = tmp_path / "one.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)

    def progress(value: WriteProgress) -> None:
        if value.stage == WriteStage.VERIFYING:
            token.cancel()

    result = service.write(
        open_files((path,), token), backend.media, WriteOptions(), token, progress
    )
    assert result.written
    assert result.verification_status == "Cancelled"
    assert backend.path.exists()


def test_unresolved_enabled_codes_fail_before_audio_preparation(tmp_path: Path) -> None:
    path = tmp_path / "one.wav"
    wave_file(path, 300 * 588)
    token = CancellationToken()
    opened = open_files((path,), token)
    opened = replace(opened, project=replace(opened.project, catalog="unknown"))
    path.unlink()

    backend = VirtualWriter(tmp_path / "recorder")
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    result = service.write(opened, backend.media, WriteOptions(), token, lambda _: None)

    assert not result.written
    assert "MCN" in result.error
    assert backend.media.blank and not backend.path.exists()
    assert not (service.root / "working").exists()
