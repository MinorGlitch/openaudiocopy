"""Explicit import conversion uses complete files and preserves the originals."""

import gc
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from openaudiocopy_flac import executable

from openaudiocopy.application.editor.document import AudioDocument
from openaudiocopy.application.editor.files import open_document, save_audio
from openaudiocopy.application.editor.opening import (
    ConversionOffer,
    convert_document,
    prepare_open,
)
from openaudiocopy.audiofiles.native_pcm import NativePcmFile
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.pcm import CD_PCM, PcmFormat
from openaudiocopy.core.pcm.conversion import CdPcmConverter
from openaudiocopy.demo.editor import write_import_example
from openaudiocopy.encoding.metadata import read_metadata
from openaudiocopy.encoding.process import EncoderError


def write_audio(
    path: Path,
    pcm_format: PcmFormat,
    values: np.ndarray,
    tags: tuple[str, ...] = (),
) -> Path:
    integers = np.rint(values * (1 << (pcm_format.bits_per_sample - 1))).astype("<i4")
    if pcm_format.bits_per_sample == 24:
        raw = integers.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    else:
        raw = integers.astype(f"<i{pcm_format.sample_bytes}").tobytes()
    if path.suffix == ".flac":
        source = path.with_suffix(".raw")
        source.write_bytes(raw)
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
                *(f"--tag={tag}" for tag in tags),
                "--output-name",
                str(path),
                str(source),
            ],
            check=True,
            capture_output=True,
        )
    else:
        if pcm_format.bits_per_sample == 8:
            raw = bytes(value ^ 128 for value in raw)
        with wave.open(str(path), "wb") as stream:
            stream.setparams(
                (
                    pcm_format.channels,
                    pcm_format.sample_bytes,
                    pcm_format.sample_rate,
                    0,
                    "NONE",
                    "",
                )
            )
            stream.writeframes(raw)
    return path


def tone(frames: int, rate: int, frequency: int = 1000) -> np.ndarray:
    values = 0.5 * np.sin(2 * np.pi * frequency * np.arange(frames) / rate)
    return np.column_stack((values, -values))


@pytest.mark.parametrize("suffix", (".wav", ".flac"))
@pytest.mark.parametrize("bits,rate", ((24, 96000), (32, 192000), (16, 48000)))
def test_open_offers_conversion_and_saves_only_a_cd_quality_copy(
    tmp_path: Path, suffix: str, bits: int, rate: int
) -> None:
    path = write_audio(
        tmp_path / ("original" + suffix),
        PcmFormat(rate, 2, bits),
        tone(rate // 4, rate),
    )
    original = path.read_bytes()
    working = tmp_path / "working"
    token = CancellationToken()
    offer = prepare_open(path, token, working_directory=working)
    assert isinstance(offer, ConversionOffer)
    assert not working.exists()

    doc = convert_document(offer, token, working_directory=working)
    assert doc.modified and doc.path is None
    assert doc.protected_source == path
    assert doc.snapshot.frames == 11025
    data = doc.snapshot.read(0, 11025, token)
    samples = np.frombuffer(data, dtype="<i2").reshape(-1, 2) / 32768
    expected = tone(11025, 44100)
    assert np.max(np.abs(samples[100:-100] - expected[100:-100])) < 0.0002

    destination = tmp_path / ("CD quality" + suffix)
    doc.check_save_path(destination)
    saved = save_audio(doc.snapshot, doc.metadata.tags, destination, None, token)
    doc.saved(doc.snapshot, saved.path, saved.sha256)
    assert not doc.modified
    loaded = open_document(destination, token, working_directory=working)
    assert loaded.snapshot.read(0, 11025, token) == data
    if suffix == ".flac":
        assert read_metadata(destination).format == CD_PCM
    assert path.read_bytes() == original


@pytest.mark.parametrize("bits", (8, 16))
def test_mono_duplication_has_no_gain_change(tmp_path: Path, bits: int) -> None:
    values = np.array([-0.5, -0.25, 0, 0.25, 0.5, 0.75]).reshape(-1, 1)
    path = write_audio(tmp_path / "mono.wav", PcmFormat(44100, 1, bits), values)
    offer = prepare_open(path, CancellationToken())
    assert isinstance(offer, ConversionOffer)
    doc = convert_document(offer, CancellationToken(), working_directory=tmp_path)
    actual = np.frombuffer(doc.snapshot.read(0, 6, CancellationToken()), dtype="<i2")
    assert np.array_equal(actual.reshape(-1, 2), np.repeat(values * 32768, 2, axis=1))


def test_cd_audio_opens_without_conversion(tmp_path: Path) -> None:
    path = write_audio(tmp_path / "cd.wav", CD_PCM, tone(4410, 44100))
    doc = prepare_open(path, CancellationToken(), working_directory=tmp_path)
    assert isinstance(doc, AudioDocument)
    assert doc.path == path and not doc.modified and doc.protected_source is None


def test_offline_import_example_uses_the_regular_conversion_path(
    tmp_path: Path,
) -> None:
    token = CancellationToken()
    path = write_import_example(tmp_path / "import example.wav", token)
    offer = prepare_open(path, token)
    assert isinstance(offer, ConversionOffer)
    assert offer.source.format == PcmFormat(96000, 2, 24)
    doc = convert_document(offer, token, working_directory=tmp_path)
    assert doc.snapshot.frames == 88200 and doc.modified
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        write_import_example(path, token)
    assert path.read_bytes() == original


def test_conversion_rejects_frequencies_above_cd_nyquist(tmp_path: Path) -> None:
    path = write_audio(
        tmp_path / "ultrasonic.flac", PcmFormat(96000, 2, 24), tone(96000, 96000, 30000)
    )
    offer = prepare_open(path, CancellationToken())
    assert isinstance(offer, ConversionOffer)
    doc = convert_document(offer, CancellationToken(), working_directory=tmp_path)
    data = doc.snapshot.read(1000, 42000, CancellationToken())
    samples = np.frombuffer(data, dtype="<i2").astype(float) / 32768
    assert np.sqrt(np.mean(samples**2)) < 0.000025


@pytest.mark.parametrize("rate", (44100, 96000))
def test_dither_and_resampling_do_not_depend_on_chunk_sizes(rate: int) -> None:
    values = np.rint(tone(20001, rate) * (1 << 31)).astype("<i4").tobytes()

    def convert(chunk_frames: int) -> bytes:
        result = []
        converter = CdPcmConverter(
            PcmFormat(rate, 2, 32), 20001, CancellationToken(), result.append
        )
        for start in range(0, len(values), chunk_frames * 8):
            converter.write(values[start : start + chunk_frames * 8])
        converter.finish()
        return b"".join(result)

    assert convert(20001) == convert(17)


@pytest.mark.parametrize("damage", ("md5", "length"))
def test_flac_conversion_keeps_complete_stream_validation(
    tmp_path: Path, damage: str
) -> None:
    path = write_audio(
        tmp_path / "bad.flac", PcmFormat(96000, 2, 24), tone(60001, 96000)
    )
    data = bytearray(path.read_bytes())
    if damage == "md5":
        data[26] ^= 1
    else:
        packed = int.from_bytes(data[18:26], "big")
        data[18:26] = ((packed & ~((1 << 36) - 1)) | 60000).to_bytes(8, "big")
    path.write_bytes(data)
    working = tmp_path / "working"
    offer = prepare_open(path, CancellationToken())
    assert isinstance(offer, ConversionOffer)
    with pytest.raises((ValueError, EncoderError)):
        convert_document(offer, CancellationToken(), working_directory=working)
    gc.collect()
    assert not list(working.glob("oac-editor-*"))
    assert path.read_bytes() == data


@pytest.mark.parametrize("tail", (1, 3, 4))
@pytest.mark.parametrize("missing", (False, True))
def test_malformed_high_resolution_wav_is_rejected_before_offering_conversion(
    tmp_path: Path, tail: int, missing: bool
) -> None:
    path = write_audio(
        tmp_path / "partial.wav", PcmFormat(96000, 2, 24), tone(100, 96000)
    )
    data = bytearray(path.read_bytes())
    data[4:8] = (int.from_bytes(data[4:8], "little") + tail).to_bytes(4, "little")
    data[40:44] = (600 + tail).to_bytes(4, "little")
    if not missing:
        data.extend(bytes(tail))
    path.write_bytes(data)
    with pytest.raises(ValueError, match="truncated|incomplete"):
        prepare_open(path, CancellationToken(), working_directory=tmp_path)
    assert path.read_bytes() == data


def test_cancelled_conversion_and_storage_limit_publish_nothing(tmp_path: Path) -> None:
    path = write_audio(
        tmp_path / "input.flac", PcmFormat(96000, 2, 24), tone(96000, 96000)
    )
    original = path.read_bytes()
    working = tmp_path / "working"
    token = CancellationToken()
    offer = prepare_open(path, token)
    assert isinstance(offer, ConversionOffer)
    with pytest.raises(ValueError, match="storage limit"):
        convert_document(offer, token, working_directory=working, maximum_bytes=100)
    assert not working.exists()

    with pytest.raises(JobCancelled):
        convert_document(
            offer, token, lambda *_: token.cancel(), working_directory=working
        )
    gc.collect()
    assert not list(working.glob("oac-editor-*"))
    assert path.read_bytes() == original


def test_conversion_rejects_a_changed_source_after_confirmation(tmp_path: Path) -> None:
    path = write_audio(
        tmp_path / "input.wav", PcmFormat(96000, 2, 24), tone(1000, 96000)
    )
    offer = prepare_open(path, CancellationToken())
    assert isinstance(offer, ConversionOffer)
    path.write_bytes(b"Replaced")
    with pytest.raises(ValueError, match="changed"):
        convert_document(offer, CancellationToken(), working_directory=tmp_path)


def test_tags_survive_and_sample_dependent_fields_are_updated(tmp_path: Path) -> None:
    path = write_audio(
        tmp_path / "tagged.flac",
        PcmFormat(96000, 2, 24),
        tone(96000, 96000),
        tags=(
            "ARTIST=First",
            "ARTIST=Second",
            "REPLAYGAIN_TRACK_GAIN=-6 dB",
            "REPLAYGAIN_TRACK_PEAK=0.5",
            'OAC_EMPHASIS_RANGES=[[0,48000,"present"],[48000,96000,"conflict"]]',
        ),
    )
    offer = prepare_open(path, CancellationToken())
    assert isinstance(offer, ConversionOffer)
    doc = convert_document(offer, CancellationToken(), working_directory=tmp_path)
    assert doc.metadata.tags.values[:2] == (("ARTIST", "First"), ("ARTIST", "Second"))
    assert not any(
        name.startswith("REPLAYGAIN_") for name, _ in doc.metadata.tags.values
    )
    assert doc.snapshot.emphasis == (
        EmphasisRegion(0, 22050, Emphasis.PRESENT),
        EmphasisRegion(22050, 44100, Emphasis.CONFLICT),
    )
    saved = save_audio(
        doc.snapshot,
        doc.metadata.tags,
        tmp_path / "copy.flac",
        None,
        CancellationToken(),
    )
    reopened = open_document(
        saved.path, CancellationToken(), working_directory=tmp_path
    )
    assert reopened.snapshot.emphasis == doc.snapshot.emphasis


def test_converted_document_refuses_original_path_and_aliases(tmp_path: Path) -> None:
    path = write_audio(
        tmp_path / "original.wav", PcmFormat(44100, 1, 16), np.zeros((100, 1))
    )
    doc = convert_document(
        ConversionOffer(NativePcmFile.inspect(path)),
        CancellationToken(),
        working_directory=tmp_path,
    )
    symlink, hardlink = tmp_path / "symlink.wav", tmp_path / "hardlink.wav"
    symlink.symlink_to(path)
    hardlink.hardlink_to(path)
    for destination in (path, symlink, hardlink):
        with pytest.raises(ValueError, match="different name"):
            doc.check_save_path(destination)
    doc.check_save_path(tmp_path / "copy.wav")


def test_unsupported_channel_layout_is_not_silently_downmixed(tmp_path: Path) -> None:
    path = write_audio(
        tmp_path / "surround.flac", PcmFormat(48000, 6, 24), np.zeros((100, 6))
    )
    with pytest.raises(ValueError, match="mono and stereo"):
        prepare_open(path, CancellationToken(), working_directory=tmp_path)
