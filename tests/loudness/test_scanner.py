import hashlib
import json
import math
import struct
from pathlib import Path

import pytest

from openaudiocopy.core.loudness.model import GainMode, Loudness, album_loudness
from openaudiocopy.core.loudness.scanner import LoudnessScanner
from openaudiocopy.core.loudness.tags import gain_edit, playback_gain
from openaudiocopy.core.models.encoding import AudioTags


def tone(seconds: int = 3, amplitude: int = 8192, frequency: int = 1000) -> bytes:
    return b"".join(
        struct.pack("<hh", value, value)
        for i in range(seconds * 44100)
        for value in (round(amplitude * math.sin(2 * math.pi * frequency * i / 44100)),)
    )


def scan(pcm: bytes, chunk: int = 8192) -> Loudness:
    scanner = LoudnessScanner()
    for offset in range(0, len(pcm), chunk * 4):
        scanner.update(pcm[offset : offset + chunk * 4])
    return scanner.result()


@pytest.mark.parametrize("chunk", [1, 441, 8192, 65536])
def test_tone_matches_independent_bs1770_reference(chunk: int) -> None:
    result = scan(tone(), chunk)
    # FFmpeg ebur128 on the same authored stereo 1 kHz/-12.04 dBFS tone:
    # integrated -12.0 LUFS. Full command and fixtures are documented separately.
    assert result.lufs == pytest.approx(-12.04, abs=0.1)
    assert result.peak == 0.25
    assert result.frames == 3 * 44100


def test_album_uses_block_weighting_not_mean_of_track_gains() -> None:
    loud = scan(tone(3, 16384))
    quiet = scan(tone(9, 4096))
    album = album_loudness((loud, quiet))
    assert loud.gain_db is not None and quiet.gain_db is not None
    assert album.peak == 0.5
    assert album.gain_db != pytest.approx((loud.gain_db + quiet.gain_db) / 2, abs=0.1)
    assert album.lufs == pytest.approx(album_loudness((quiet, loud)).lufs, abs=1e-12)


def test_silence_short_audio_and_partial_frames() -> None:
    assert scan(bytes(44100 * 4)).gain_db is None
    assert scan(tone()[: 100 * 4]).gain_db is None
    with pytest.raises(ValueError, match="incomplete"):
        LoudnessScanner().update(b"\x00")


def test_gain_tags_and_safe_playback() -> None:
    tags = gain_edit(scan(tone())).apply(AudioTags())
    assert playback_gain(tags, GainMode.OFF).multiplier == 1
    assert playback_gain(tags, GainMode.TRACK).db == pytest.approx(-6, abs=0.1)
    unsafe = AudioTags(
        (("REPLAYGAIN_TRACK_GAIN", "+20 dB"), ("REPLAYGAIN_TRACK_PEAK", "0.5"))
    )
    assert playback_gain(unsafe, GainMode.TRACK).multiplier == pytest.approx(2)
    assert playback_gain(unsafe, GainMode.TRACK).limited
    assert not playback_gain(unsafe, GainMode.ALBUM).available


def test_frozen_independent_ffmpeg_measurements() -> None:
    reference = json.loads(
        (Path(__file__).parents[1] / "fixtures/loudness/ffmpeg.json").read_text()
    )
    signals = {
        "tone": tone(),
        "stepped": tone(2, 16384) + bytes(44100 * 4 * 2) + tone(4, 2048),
        "alternating": tone(2, 8192, 80) + tone(2, 8192, 9000),
    }
    for name, pcm in signals.items():
        expected = reference["results"][name]
        assert hashlib.sha256(pcm).hexdigest() == expected["pcm_sha256"]
        measured = scan(pcm)
        assert measured.lufs == pytest.approx(expected["lufs"], abs=0.1)
        assert 20 * math.log10(measured.peak) == pytest.approx(
            expected["peak_dbfs"], abs=0.1
        )
