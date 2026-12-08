"""Mixed emphasis must not weaken complete-file validation before tag writing."""

import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from support.codecs import encode, pcm

from openaudiocopy.application.loudness.scanning import scan_files
from openaudiocopy.audiofiles.loudness import scan_file
from openaudiocopy.audiofiles.source import FileSource
from openaudiocopy.audiofiles.validation import check_audio
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.emphasis import Emphasis, EmphasisRegion
from openaudiocopy.core.models.encoding import AudioTags, OutputPreset
from openaudiocopy.core.pcm.emphasis_tags import with_emphasis
from openaudiocopy.encoding.process import EncoderError


@pytest.mark.parametrize("damage", ["md5", "declared_length"])
@pytest.mark.parametrize("cached", [False, True])
def test_invalid_complete_stream_cannot_publish_or_reuse_a_loudness_scan(
    tmp_path: Path,
    damage: str,
    cached: bool,
) -> None:
    path = tmp_path / "invalid.flac"
    frames = 60000
    tags = with_emphasis(
        AudioTags(),
        (
            EmphasisRegion(0, 30000, Emphasis.PRESENT),
            EmphasisRegion(30000, frames, Emphasis.ABSENT),
        ),
    )
    encode(path, OutputPreset(), pcm(frames + (damage == "declared_length")), tags)
    data = bytearray(path.read_bytes())
    assert data[:4] == b"fLaC" and int.from_bytes(data[5:8], "big") == 34
    if damage == "md5":
        data[26] ^= 1
    else:
        packed = int.from_bytes(data[18:26], "big")
        data[18:26] = ((packed & ~((1 << 36) - 1)) | frames).to_bytes(8, "big")
    path.write_bytes(data)
    original = path.read_bytes()
    token = CancellationToken()
    with pytest.raises((ValueError, EncoderError)):
        check_audio(FileSource.inspect(path), token)
    with pytest.raises((ValueError, EncoderError)):
        scan_file(path, token)

    cache = tmp_path / "scans.sqlite"
    if cached:
        with closing(sqlite3.connect(cache)) as db, db:
            db.execute(
                "CREATE TABLE replaygain2 "
                "(sha256 TEXT PRIMARY KEY, measurement TEXT NOT NULL)"
            )
            old = json.dumps(
                dict(
                    frames=frames,
                    peak=0.5,
                    energies=base64.b64encode(b"").decode("ascii"),
                )
            )
            db.execute(
                "INSERT INTO replaygain2 VALUES (?, ?)",
                (hashlib.sha256(original).hexdigest(), old),
            )
    with pytest.raises((ValueError, EncoderError)):
        scan_files((path,), token, album=True, cache_path=cache)
    assert path.read_bytes() == original
