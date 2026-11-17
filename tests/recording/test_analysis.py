import struct
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.pcm import PcmFormat
from openaudiocopy.recording.analysis import recording_peak
from openaudiocopy.recording.files import RecordingFile


@pytest.mark.parametrize("bits", [16, 32])
def test_completed_recording_peak_handles_negative_full_scale_and_silence(
    tmp_path: Path, bits: int
) -> None:
    path = tmp_path / "recording.wav"
    format = PcmFormat(44100, 2, bits)
    file = RecordingFile(path, format)
    code = "h" if bits == 16 else "i"
    file.append(struct.pack(f"<{code}{code}", -(1 << (bits - 1)), 0))
    file.finish()
    before = path.read_bytes()

    assert recording_peak(path, CancellationToken()) == (0.0, None)
    assert path.read_bytes() == before


def test_completed_recording_peak_is_cancellable(tmp_path: Path) -> None:
    path = tmp_path / "recording.wav"
    file = RecordingFile(path, PcmFormat(44100, 1, 16))
    file.append(struct.pack("<h", 16384) * 10000)
    file.finish()
    assert recording_peak(path, CancellationToken())[0] == pytest.approx(-6.0206)

    token = CancellationToken()
    token.cancel()
    with pytest.raises(JobCancelled):
        recording_peak(path, token)
