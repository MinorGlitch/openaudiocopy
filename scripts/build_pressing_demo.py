"""Freeze other-pressing records from clean demo audio, never from device faults."""

import hashlib
import json
import struct
from pathlib import Path

from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SampleFrameCount, SampleFramePosition
from openaudiocopy.core.pcm.accuraterip import AccurateRipChecksums
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.demo.audio import AlbumPcm
from openaudiocopy.demo.catalog import ALBUMS

ROOT = Path(__file__).resolve().parents[1] / "src/openaudiocopy/demo/data"


def build() -> None:
    manifest = {}
    for album in ALBUMS:
        source = AlbumPcm(album.layout)
        tracks = tuple(t for t in album.layout.tracks if t.kind == TrackKind.AUDIO)
        identity = disc_id(album.layout)
        response = bytearray()
        for offset, confidence in ((47, 12), (-113, 7)):
            response.extend(
                struct.pack(
                    "<BIII", identity.tracks, identity.id1, identity.id2, identity.cddb
                )
            )
            for index, track in enumerate(tracks):
                checksums = AccurateRipChecksums(
                    track.frames, first=index == 0, last=index == len(tracks) - 1
                )
                for first in range(0, track.frames, 65536):
                    pcm = source.read(
                        SampleFramePosition(track.start * 588 + first + offset),
                        SampleFrameCount(min(65536, track.frames - first)),
                    )
                    checksums.update(pcm)
                response.extend(
                    struct.pack("<BII", confidence, checksums.digest().v1, 0)
                )
        filename = f"{album.key}.pressings.bin"
        (ROOT / filename).write_bytes(response)
        manifest[album.key] = {
            "file": filename,
            "sha256": hashlib.sha256(response).hexdigest(),
            "offsets": [47, -113],
        }
    (ROOT / "pressings.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    build()
