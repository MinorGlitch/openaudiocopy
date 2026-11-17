import wave
from pathlib import Path

import pytest

from openaudiocopy.application.writing.project import open_files
from openaudiocopy.application.writing.service import WritingService
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import AudioDrive, DeviceError, DeviceErrorCode
from openaudiocopy.core.writing.devices import WriteOptions
from openaudiocopy.demo.writing import VirtualWriter


@pytest.mark.parametrize("correction", [-47, 47])
def test_corrected_readback_uses_actual_disc_edges(
    tmp_path: Path, correction: int
) -> None:
    path = tmp_path / "edges.wav"
    pcm = bytes(2352) + b"\x34\x12\x21\x43" * (298 * 588) + bytes(2352)
    with wave.open(str(path), "wb") as output:
        output.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    cancel = CancellationToken()
    opened = open_files((path,), cancel)

    for overread in (False, True):
        backend = VirtualWriter(tmp_path / "recorder")
        service = WritingService(
            backend, tmp_path / "jobs", backend.load, backend.reserve
        )
        result = service.write(
            opened,
            backend.media,
            WriteOptions(write_offset=correction, overread=overread),
            cancel,
            lambda _: None,
            read_correction=correction,
        )
        assert result.written, result.error
        assert result.verification is not None, result.error
        assert result.verification.missing_frames == (0 if overread else 47)
        assert result.verification.matched == overread


def test_readback_waits_for_mount_without_restarting_write(tmp_path: Path) -> None:
    from .test_preparation import wave_file

    path = tmp_path / "source.wav"
    wave_file(path, 300 * 588)
    cancel = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder")
    calls = 0

    def load(identifier: str, token: CancellationToken) -> AudioDrive:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise DeviceError(DeviceErrorCode.NO_MEDIA, "Mounting")
        return backend.load(identifier, token)

    service = WritingService(backend, tmp_path / "jobs", load, backend.reserve)
    result = service.write(
        open_files((path,), cancel),
        backend.media,
        WriteOptions(),
        cancel,
        lambda _: None,
    )
    assert result.written and result.verification_status == "Matched"
    assert calls == 2
