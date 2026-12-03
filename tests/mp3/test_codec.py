"""Real encoders, independent decoding, metadata multiplicity and damaged streams."""

import math
import shutil
import struct
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from openaudiocopy_mp3 import encoder
from support.audio import write_audio
from support.encoding import PNG, pcm_input
from support.mp3 import decode

from openaudiocopy.application.conversion.model import ConversionOptions
from openaudiocopy.application.conversion.prepare import prepare_conversion
from openaudiocopy.audiofiles.mp3 import inspect_mp3
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.codec import ValidationKind
from openaudiocopy.core.models.encoding import (
    AudioPicture,
    AudioTags,
    BitrateMode,
    Mp3Settings,
    OutputPreset,
)
from openaudiocopy.core.models.id3 import Id3Settings, Id3Text, Id3Version
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.id3 import grouped_tags, read_metadata
from openaudiocopy.encoding.input import prepare_metadata
from openaudiocopy.encoding.mp3 import Mp3Adapter
from openaudiocopy.encoding.process import EncoderError


@pytest.mark.parametrize("mode", list(BitrateMode))
@pytest.mark.parametrize("tags_enabled", [True, False])
def test_real_modes_gapless_length_repeated_tags_and_artwork(
    tmp_path: Path, mode: BitrateMode, tags_enabled: bool
) -> None:
    source = pcm_input(tmp_path)
    preset = OutputPreset(
        identifier="mp3",
        settings=Mp3Settings(mode=mode),
        write_tags=tags_enabled,
        embed_cover=tags_enabled,
    )
    tags = AudioTags(
        (
            ("TITLE", "曲 Ω"),
            ("ARTIST", "One"),
            ("ARTIST", "Two"),
            ("COMPOSER", "C1"),
            ("COMPOSER", "C2"),
            ("GENRE", "Jazz"),
            ("GENRE", "Fusion"),
            ("COMMENT", "First\nline"),
            ("COMMENT", "Second"),
            ("MUSICBRAINZ_TRACKID", "recording-id"),
            ("CUSTOM FIELD", "value"),
        ),
        (AudioPicture(PNG, 3, "Front"), AudioPicture(PNG, 4, "Back")),
    )
    token, adapter = CancellationToken(), Mp3Adapter()
    # ID3v2.4 keeps repeated values apart; v2.3 joins them with /.
    v24 = Id3Settings(version=Id3Version.V2_4, text=Id3Text.UTF8)
    metadata = prepare_metadata(tags, preset, v24)
    output = tmp_path / "- 曲 with spaces.mp3"
    validation = adapter.encode(
        source.path,
        output,
        source.digest,
        metadata,
        preset,
        adapter.resolve(preset, token),
        token,
        lambda *_: None,
    )
    assert validation.kind == ValidationKind.LOSSY_AUDIO
    assert validation.source_frames == validation.decoded.frames == source.digest.frames
    assert validation.decoded.sha256 != source.digest.sha256
    assert validation.encoder_delay > 0 and validation.encoder_padding > 0
    actual, warnings = read_metadata(output)
    assert not warnings
    assert grouped_tags(actual.values) == grouped_tags(metadata.values)
    assert set(actual.pictures) == (set(tags.pictures) if tags_enabled else set())
    complete = decode(output)
    assert len(complete) == source.digest.frames * 4
    assert decode(output, 47, 2000) == complete[47 * 4 : 2000 * 4]

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        other = subprocess.check_output(
            [ffmpeg, "-v", "error", "-i", str(output), "-f", "s16le", "-"]
        )
        assert len(other) == len(complete)
        # Independent decoders can round differently; their aligned PCM must agree
        # within two quantization units, without silently changing sample counts.
        a = struct.unpack("<" + "h" * (len(complete) // 2), complete)
        b = struct.unpack("<" + "h" * (len(other) // 2), other)
        assert max(abs(x - y) for x, y in zip(a, b, strict=True)) <= 2


@pytest.mark.parametrize(
    "damage", ["truncated_byte", "missing_frame", "audio", "header", "garbage"]
)
def test_reject_damaged_or_incomplete_mp3(tmp_path: Path, damage: str) -> None:
    source = pcm_input(tmp_path)
    preset = OutputPreset(settings=Mp3Settings())
    adapter, token = Mp3Adapter(), CancellationToken()
    output = tmp_path / "audio.mp3"
    metadata = prepare_metadata(AudioTags(), preset)
    adapter.encode(
        source.path,
        output,
        source.digest,
        metadata,
        preset,
        adapter.resolve(preset, token),
        token,
        lambda *_: None,
    )
    data = bytearray(output.read_bytes())
    info = inspect_mp3(output)
    if damage == "truncated_byte":
        del data[-1:]
    elif damage == "missing_frame":
        del data[-384:]
    elif damage == "audio":
        data[-30] ^= 1
    elif damage == "header":
        data[info.id3_size + 180] ^= 1
    else:
        data += b"unrecognized tail"
    output.write_bytes(data)
    with pytest.raises(ValueError):
        inspect_mp3(output)


def test_selected_executable_and_wrong_settings_are_checked(tmp_path: Path) -> None:
    source = pcm_input(tmp_path)
    executable = tmp_path / ("custom lame" + encoder().suffix)
    shutil.copy2(encoder(), executable)
    preset = OutputPreset(
        settings=Mp3Settings(mode=BitrateMode.CBR), executable=str(executable)
    )
    adapter, token = Mp3Adapter(), CancellationToken()
    identity = adapter.resolve(preset, token)
    assert not identity.bundled and identity.executable == executable
    metadata = prepare_metadata(AudioTags(), preset)
    output = tmp_path / "audio.mp3"
    adapter.encode(
        source.path,
        output,
        source.digest,
        metadata,
        preset,
        identity,
        token,
        lambda *_: None,
    )
    with pytest.raises(EncoderError, match="bitrate"):
        adapter.verify(
            output,
            source.digest,
            metadata,
            replace(
                preset, settings=Mp3Settings(mode=BitrateMode.CBR, bitrate_kbps=128)
            ),
            token,
            lambda _: None,
        )
    with pytest.raises(EncoderError, match="changed"):
        adapter.encode(
            source.path,
            output,
            source.digest,
            metadata,
            preset,
            replace(identity, sha256="wrong"),
            token,
            lambda *_: None,
        )


def test_unrepresentable_metadata_is_rejected_before_encoding() -> None:
    preset = OutputPreset(settings=Mp3Settings())
    tags = AudioTags(pictures=(AudioPicture(PNG, 3), AudioPicture(PNG, 4)))
    with pytest.raises(EncoderError, match="unique description"):
        Mp3Adapter.validate_metadata(prepare_metadata(tags, preset))


def _audio() -> bytes:
    return b"".join(
        struct.pack(
            "<hh",
            int(18000 * math.sin(i * 0.133) + 7000 * math.sin(i * 0.017)),
            int(14000 * math.sin(i * 0.021) + 11000 * math.cos(i * 0.213)),
        )
        for i in range(44100 * 3)
    )


@pytest.mark.parametrize(
    "settings",
    [
        Mp3Settings(vbr_quality=9),
        Mp3Settings(vbr_quality=0),
        Mp3Settings(mode=BitrateMode.ABR, bitrate_kbps=32),
        Mp3Settings(mode=BitrateMode.CBR, bitrate_kbps=64),
    ],
)
def test_addressed_decode_matches_full_decode_beyond_initial_frames(
    tmp_path: Path, settings: Mp3Settings
) -> None:
    pcm = _audio()
    raw = tmp_path / "source.pcm"
    raw.write_bytes(pcm)
    checksums = PcmChecksums()
    checksums.update(pcm)
    preset = OutputPreset(identifier="mp3", settings=settings)
    output = tmp_path / "audio.mp3"
    token = CancellationToken()
    Mp3Adapter.encode(
        raw,
        output,
        checksums.digest(),
        prepare_metadata(AudioTags(), preset),
        preset,
        Mp3Adapter.resolve(preset, token),
        token,
        lambda *_: None,
    )
    full = decode(output)
    for start in (44100, 44101, 88000, 110000):
        end = min(44100 * 3, start + 4000)
        assert decode(output, start, end) == full[start * 4 : end * 4], start


@pytest.mark.parametrize("bitrate", [32, 40, 48, 56])
def test_unavailable_gapless_cbr_is_refused_before_queueing(
    tmp_path: Path, bitrate: int
) -> None:
    source = tmp_path / "source.wav"
    write_audio(source, _audio())
    with pytest.raises(ValueError):
        preset = OutputPreset(
            identifier="mp3",
            settings=Mp3Settings(mode=BitrateMode.CBR, bitrate_kbps=bitrate),
        )
        prepare_conversion(
            (source,),
            tmp_path,
            ConversionOptions((preset,)),
            CancellationToken(),
        )
    assert not list(tmp_path.glob("Converted audio-*"))
