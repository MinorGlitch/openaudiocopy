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
def test_corrected_readback_leaves_unreachable_edge_samples_uncompared(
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
        # A write offset of -correction moves the audio `correction` samples
        # later on the disc, which the read correction then takes back.
        result = service.write(
            opened,
            backend.media,
            WriteOptions(write_offset=-correction, overread=overread),
            cancel,
            lambda _: None,
            read_correction=correction,
        )
        assert result.written, result.error
        verification = result.verification
        assert verification is not None, result.error

        # The write correction dropped 47 samples at one end, and without
        # reading past the disc's edge the read correction cannot reach them
        # either. They are counted, not compared: neither missing nor wrong.
        assert verification.missing_frames == 0
        assert verification.matched
        assert result.verification_status == "Matched"
        assert (
            verification.uncompared_leading_frames,
            verification.uncompared_trailing_frames,
        ) == ((47, 0) if correction < 0 else (0, 47))
        assert verification.comparison.compared_frames == 300 * 588 - 47
        end = "first" if correction < 0 else "last"
        assert any(f"did not compare the {end} 47" in note for note in result.notes)
        assert not result.warnings


def test_read_correction_alone_leaves_only_unreachable_samples_uncompared(
    tmp_path: Path,
) -> None:
    from support.writing import wave_file

    path = tmp_path / "source.wav"
    wave_file(path, 300 * 588)
    cancel = CancellationToken()
    backend = VirtualWriter(tmp_path / "recorder", read_correction=47)
    service = WritingService(backend, tmp_path / "jobs", backend.load, backend.reserve)
    result = service.write(
        open_files((path,), cancel),
        backend.media,
        WriteOptions(),
        cancel,
        lambda _: None,
        read_correction=47,
    )
    assert result.verification is not None, result.error
    assert result.verification_status == "Matched"
    assert result.verification.uncompared_trailing_frames == 47
    assert result.verification.missing_frames == 0


def test_readback_waits_for_mount_without_restarting_write(tmp_path: Path) -> None:
    from support.writing import wave_file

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
