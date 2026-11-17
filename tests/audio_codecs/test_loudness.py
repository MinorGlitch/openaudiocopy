import struct
from pathlib import Path

import pytest
from mutagen.ogg import OggPage

from openaudiocopy.application.tagging.job import apply_changes
from openaudiocopy.application.tagging.prepare import prepare_changes, scan_files
from openaudiocopy.audiofiles.loudness import scan_file, tag_changes
from openaudiocopy.audiofiles.metadata import read_file_metadata
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.loudness.model import GainMode
from openaudiocopy.core.loudness.tags import playback_gain
from openaudiocopy.core.models.encoding import AudioTags

from .helpers import decode, encode, pcm
from .test_adapters import OPUS


def test_opus_header_gain_is_applied_once_and_tagging_preserves_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audio.opus"
    encode(path, OPUS, pcm())
    unadjusted = struct.unpack("<88294h", decode(path))
    with path.open("rb") as stream:
        first = OggPage(stream)
        remaining = stream.read()
    head = bytearray(first.packets[0])
    struct.pack_into("<h", head, 16, -6 * 256)
    first.packets[0] = bytes(head)
    path.write_bytes(first.write() + remaining)
    attenuated = decode(path)
    values = struct.unpack("<88294h", attenuated)
    ratio = (sum(v * v for v in values) / sum(v * v for v in unadjusted)) ** 0.5
    assert ratio == pytest.approx(10 ** (-6 / 20), rel=0.001)
    token = CancellationToken()
    measured = scan_file(path, token).measurement
    edit = tag_changes(path, measured)
    result = apply_changes(
        prepare_changes(scan_files((path,), token), {path: edit}, token), token
    )
    assert result.status == "Completed", result.error
    assert decode(path) == attenuated
    tags = dict(read_file_metadata(path).tags.values)
    assert "REPLAYGAIN_TRACK_GAIN" not in tags
    assert measured.gain_db is not None
    assert int(tags["R128_TRACK_GAIN"]) == round((measured.gain_db - 5) * 256)


def test_r128_playback_uses_same_target_and_safe_amplification_limit() -> None:
    tags = AudioTags((("R128_TRACK_GAIN", "-2560"), ("R128_ALBUM_GAIN", "0")))
    track = playback_gain(tags, GainMode.TRACK)
    album = playback_gain(tags, GainMode.ALBUM)
    assert track.db == -5 and not track.limited
    assert album.db == 0 and album.limited
    assert playback_gain(tags, GainMode.OFF).db == 0
