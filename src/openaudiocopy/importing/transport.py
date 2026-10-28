"""Small JSON transport for native records crossing the isolated-reader boundary."""

import base64
import json
from dataclasses import asdict

from openaudiocopy.core.models.checksums import result_from_dict
from openaudiocopy.library.model import (
    AlbumMetadata,
    Artwork,
    DiscIdentifier,
    DiscRecord,
    TrackRecord,
)


def encode_record(record: DiscRecord) -> str:
    return json.dumps(
        {
            "metadata": asdict(record.metadata),
            "tracks": [asdict(track) for track in record.tracks],
            "lead_out": record.lead_out,
            "tags": record.tags,
            "checksums": [asdict(value) for value in record.checksums],
            "identifiers": [asdict(value) for value in record.identifiers],
            "artwork": [
                {
                    "media_type": art.media_type,
                    "role": art.role,
                    "data": base64.b64encode(art.data).decode("ascii"),
                }
                for art in record.artwork
            ],
        },
        ensure_ascii=True,
        allow_nan=False,
    )


def decode_record(text: str) -> DiscRecord:
    data = json.loads(text)
    if not isinstance(data, dict) or set(data) != {
        "metadata",
        "tracks",
        "lead_out",
        "identifiers",
        "artwork",
        "checksums",
        "tags",
    }:
        raise ValueError("Invalid record from import worker")

    return DiscRecord(
        AlbumMetadata(**data["metadata"]),
        tuple(
            TrackRecord(
                **(track | {"tags": tuple(tuple(pair) for pair in track["tags"])})
            )
            for track in data["tracks"]
        ),
        data["lead_out"],
        tuple(DiscIdentifier(**value) for value in data["identifiers"]),
        tuple(
            Artwork(
                base64.b64decode(art["data"], validate=True),
                art["media_type"],
                art["role"],
            )
            for art in data["artwork"]
        ),
        checksums=tuple(result_from_dict(value) for value in data["checksums"]),
        tags=tuple(tuple(pair) for pair in data["tags"]),
    )
