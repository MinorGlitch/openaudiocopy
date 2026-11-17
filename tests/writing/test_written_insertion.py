import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, ReadSession
from openaudiocopy.core.writing.devices import (
    PreparedDisc,
    Progress,
    WritableMedia,
    WriteCompletion,
    WriteCompletionAction,
    WriteOptions,
)
from openaudiocopy.demo.writing import RecordedDrive, VirtualWriter

from .test_preparation import wave_file


@pytest.mark.parametrize(
    "action", [WriteCompletionAction.LEAVE, WriteCompletionAction.EJECT]
)
@pytest.mark.parametrize("replacement", [True, False])
def test_readback_requires_the_written_insertion_before_opening_audio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: WriteCompletionAction,
    replacement: bool,
) -> None:
    source = tmp_path / "audio.wav"
    wave_file(source, 300 * 588)
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    opened: list[str] = []
    original_open = RecordedDrive.open

    @contextmanager
    def open_reader(
        self: RecordedDrive, media_id: str, *, cancel: CancellationToken | None = None
    ) -> Iterator[ReadSession]:
        opened.append(media_id)
        with original_open(self, media_id, cancel=cancel) as session:
            yield session

    monkeypatch.setattr(RecordedDrive, "open", open_reader)

    def load(identifier: str, cancel: CancellationToken) -> AudioDrive:
        if replacement:
            # Same layout and exact PCM; only the insertion distinguishes it.
            backend.media = replace(backend.media, generation="replacement")
        return backend.load(identifier, cancel)

    service = WritingService(
        backend, tmp_path / "jobs", load, backend.reserve, finish_disc=backend.finish
    )
    result = service.write(
        open_files((source,), token),
        backend.media,
        WriteOptions(completion=action),
        token,
        lambda _: None,
    )
    assert result.written and result.status == "Written"
    if replacement:
        assert result.verification_status == "Failed"
        assert "removed or replaced" in result.error
        assert result.verification is None and not opened
        assert not backend.tray_open
        assert result.completion_status == "Not requested"
    else:
        assert result.verification_status == "Matched"
        assert result.verification is not None and opened
        assert not result.error
        assert backend.tray_open == (action == WriteCompletionAction.EJECT)
    assert result.report is not None
    saved = json.loads(result.report.read_text())
    assert saved["written_generation"] != "replacement"
    assert saved["result"]["verification_status"] == result.verification_status


@pytest.mark.parametrize(
    "action", [WriteCompletionAction.LEAVE, WriteCompletionAction.EJECT]
)
@pytest.mark.parametrize("verify", [True, False])
def test_missing_final_generation_never_authorizes_readback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: WriteCompletionAction,
    verify: bool,
) -> None:
    source = tmp_path / "audio.wav"
    wave_file(source, 300 * 588)
    token = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    original_write = backend.write

    def write(
        media: WritableMedia,
        disc: PreparedDisc,
        options: WriteOptions,
        cancel: CancellationToken,
        progress: Progress,
    ) -> WriteCompletion:
        completed = original_write(media, disc, options, cancel, progress)
        return replace(completed, generation=None, warnings=("Insertion query failed",))

    monkeypatch.setattr(backend, "write", write)
    loads: list[str] = []

    def load(identifier: str, cancel: CancellationToken) -> AudioDrive:
        loads.append(identifier)
        return backend.load(identifier, cancel)

    service = WritingService(
        backend, tmp_path / "jobs", load, backend.reserve, finish_disc=backend.finish
    )
    result = service.write(
        open_files((source,), token),
        backend.media,
        WriteOptions(verify=verify, completion=action),
        token,
        lambda _: None,
    )
    assert result.written and result.status == "Written"
    assert result.verification is None and not loads
    assert not backend.tray_open
    assert "Insertion query failed" in result.warnings
    if verify:
        assert result.verification_status == "Failed"
        assert "insertion could not be confirmed" in result.error
        assert result.completion_status == "Not requested"
    else:
        assert result.verification_status == "Not requested"
        assert not result.error
        assert result.completion_status == (
            "Failed" if action == WriteCompletionAction.EJECT else "Left loaded"
        )
