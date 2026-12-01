"""A tagged FLAC source and an interrupted conversion child process."""

import subprocess
import sys
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.encoding import AudioPicture, AudioTags, OutputPreset
from openaudiocopy.core.pcm.checksums import PcmChecksums
from openaudiocopy.encoding.flac import encode_flac, resolve_encoder
from openaudiocopy.encoding.input import prepare_metadata
from support.encoding import PNG, pcm


def tagged_flac(path: Path) -> AudioTags:
    raw = path.with_suffix(".pcm")
    raw.write_bytes(pcm())
    digest = PcmChecksums()
    digest.update(pcm())
    preset = OutputPreset()
    tags = AudioTags(
        values=(
            ("ARTIST", "One"),
            ("ARTIST", "Two"),
            ("ARTIST", "Two"),
            ("COMPOSER", "A; B"),
            ("COMPOSER", "C"),
            ("GENRE", "Jazz"),
            ("GENRE", "Fusion"),
            ("COMMENT", "first\nline"),
            ("COMMENT", "second"),
            ("TITLE", "Song"),
            ("ALBUM", "Record"),
            ("ALBUMARTIST", "Ensemble"),
            ("TRACKNUMBER", "2"),
        ),
        pictures=(
            AudioPicture(PNG, 3, "Front cover"),
            AudioPicture(PNG, 4, "Back cover Ω"),
        ),
    )
    token = CancellationToken()
    encode_flac(
        raw,
        path,
        digest.digest(),
        prepare_metadata(tags, preset),
        preset,
        resolve_encoder(preset, token),
        token,
        lambda *_: None,
    )
    raw.unlink()
    return tags


def interrupt(root: Path, stage: str, codec: str = "flac") -> Path:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.conversion.restart_child",
            str(root),
            stage,
            codec,
        ],
        timeout=30,
    )
    assert result.returncode == 71
    return Path((root / "result-directory.txt").read_text())
