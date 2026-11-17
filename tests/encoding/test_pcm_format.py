"""File inspection and encoder validation have different format requirements."""

import subprocess
import wave
from pathlib import Path

import pytest
from openaudiocopy_flac import executable

from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import OutputPreset
from openaudiocopy.core.models.pcm import CD_PCM, PcmFormat, UnsupportedPcmFormat
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import verify_flac
from openaudiocopy.encoding.input import EncoderMetadata
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.process import EncoderError


def flac_file(directory: Path, pcm_format: PcmFormat) -> Path:
    source = directory / "source.raw"
    source.write_bytes(bytes(1024 * pcm_format.frame_bytes))
    destination = directory / "input.flac"
    subprocess.run(
        [
            str(executable()),
            "--silent",
            "--force-raw-format",
            "--endian=little",
            "--sign=signed",
            f"--channels={pcm_format.channels}",
            f"--bps={pcm_format.bits_per_sample}",
            f"--sample-rate={pcm_format.sample_rate}",
            "--tag=TITLE=High resolution",
            "--output-name",
            str(destination),
            str(source),
        ],
        check=True,
        capture_output=True,
    )
    return destination


@pytest.mark.parametrize(
    "pcm_format",
    [
        CD_PCM,
        PcmFormat(44100, 2, 24),
        PcmFormat(48000, 2, 16),
        PcmFormat(96000, 2, 24),
        PcmFormat(192000, 2, 32),
        PcmFormat(44100, 1, 16),
        PcmFormat(48000, 6, 24),
    ],
)
def test_inspection_reads_the_actual_format_and_tags(
    tmp_path: Path, pcm_format: PcmFormat
) -> None:
    path = flac_file(tmp_path, pcm_format)
    before = path.read_bytes()
    metadata = read_metadata(path)

    assert metadata.format == pcm_format
    assert metadata.frames == 1024
    assert read_file_metadata(path).tags.values == (("TITLE", "High resolution"),)
    assert path.read_bytes() == before


def test_cd_reader_reports_input_format_without_claiming_output_changed(
    tmp_path: Path,
) -> None:
    actual = PcmFormat(96000, 2, 24)
    path = flac_file(tmp_path, actual)

    with pytest.raises(UnsupportedPcmFormat) as failure:
        FileSource.inspect(path)

    assert failure.value.actual == actual
    assert "96 kHz, 24-bit, stereo" in str(failure.value)
    assert "output changed" not in str(failure.value)


def test_encoder_output_still_requires_the_planned_pcm_format(tmp_path: Path) -> None:
    path = flac_file(tmp_path, PcmFormat(48000, 2, 16))
    expected = PcmChecksums()
    expected.update(bytes(1024 * CD_PCM.frame_bytes))

    with pytest.raises(EncoderError, match="FLAC output changed the PCM format"):
        verify_flac(
            path,
            expected.digest(),
            EncoderMetadata(values=(("TITLE", "High resolution"),)),
            OutputPreset(),
            CancellationToken(),
            lambda _done: None,
        )


@pytest.mark.parametrize("actual", [PcmFormat(44100, 1, 16), PcmFormat(48000, 2, 24)])
def test_wav_reports_unsupported_format_before_cd_frame_validation(
    tmp_path: Path, actual: PcmFormat
) -> None:
    path = tmp_path / "input.wav"
    with wave.open(str(path), "wb") as writer:
        writer.setparams(
            (actual.channels, actual.sample_bytes, actual.sample_rate, 0, "NONE", "")
        )
        writer.writeframes(bytes(3 * actual.frame_bytes))

    with pytest.raises(UnsupportedPcmFormat) as failure:
        FileSource.inspect(path)

    assert failure.value.actual == actual


@pytest.mark.parametrize("field", ["sample_rate", "bits_per_sample"])
def test_malformed_stream_format_remains_invalid(tmp_path: Path, field: str) -> None:
    path = flac_file(tmp_path, CD_PCM)
    data = bytearray(path.read_bytes())
    packed = int.from_bytes(data[18:26], "big")
    if field == "sample_rate":
        packed &= (1 << 44) - 1
    else:
        packed &= ~(31 << 36)
    data[18:26] = packed.to_bytes(8, "big")
    path.write_bytes(data)

    with pytest.raises(EncoderError, match="Invalid FLAC PCM format"):
        read_metadata(path)
