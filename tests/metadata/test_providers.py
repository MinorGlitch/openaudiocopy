"""Disc identity, exact medium mapping and shared-cache provider behavior."""

import json
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from support.http import ScriptedTransport
from support.musicbrainz import RELEASE, MusicBrainzService, png, response
from support.outputs import image_drive

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.external.cover_art import CoverArtProvider
from openaudiocopy.external.http import TransportError
from openaudiocopy.external.musicbrainz.disc import disc_id
from openaudiocopy.external.musicbrainz.parser import VARIOUS_ARTISTS, parse_candidates
from openaudiocopy.external.musicbrainz.provider import MusicBrainzProvider
from openaudiocopy.external.resources import FetchMode
from openaudiocopy.metadata.artwork import inspect_artwork


def test_guest_credits_do_not_make_a_various_artists_release() -> None:
    layout = image_drive().layout
    body = json.loads(response(layout))
    candidate = parse_candidates(json.dumps(body).encode(), layout)[0]
    assert candidate.record.metadata.various_artists is False
    body["releases"][0]["artist-credit"] = [
        {"name": "Various Artists", "artist": {"id": VARIOUS_ARTISTS}}
    ]
    candidate = parse_candidates(json.dumps(body).encode(), layout)[0]
    assert candidate.record.metadata.various_artists is True


@pytest.mark.parametrize(
    ("first", "offsets", "sectors", "expected"),
    [
        (1, [150], 44942, "ANJa4DGYN_ktpzOwvVPtcjwP7mE-"),
        (
            2,
            [150, 11512, 34143, 50747, 63640, 98491, 123534, 174410, 195438, 201127],
            225781,
            "6RDuz0d7.M5SVMLe1z4DP0yaEC8-",
        ),
    ],
)
def test_disc_id_matches_libdiscid_reference_vectors(
    first: int, offsets: list[int], sectors: int, expected: str
) -> None:
    # Public reference vectors: metabrainz/python-discid, test_discid.py.
    layout = DiscLayout(
        media_id="reference",
        lead_out=SectorAddress(sectors - 150),
        tracks=tuple(
            DiscTrack(first + i, SectorAddress(start - 150), SectorAddress(end - 150))
            for i, (start, end) in enumerate(
                zip(offsets, [*offsets[1:], sectors], strict=True)
            )
        ),
    )
    assert disc_id(layout) == expected
    assert (
        disc_id(
            replace(
                layout,
                tracks=tuple(
                    replace(t, pregap_known=False, indices_complete=False)
                    for t in layout.tracks
                ),
            )
        )
        == expected
    )


def test_later_data_session_does_not_change_musicbrainz_audio_id() -> None:
    source = image_drive().layout
    layout = DiscLayout(
        media_id="extra",
        tracks=(
            *source.tracks,
            DiscTrack(
                3, SectorAddress(11428), SectorAddress(11500), kind=TrackKind.DATA
            ),
        ),
        lead_out=SectorAddress(11500),
        sessions=(
            DiscSession(1, 1, 2, source.lead_out),
            DiscSession(2, 3, 3, SectorAddress(11500)),
        ),
    )
    assert disc_id(layout) == disc_id(source)


def test_provider_maps_tracks_and_repeated_fields_and_uses_cache(
    tmp_path: Path,
) -> None:
    layout = image_drive().layout
    transport = ScriptedTransport(MusicBrainzService(layout))
    client = transport.client(tmp_path)
    provider = MusicBrainzProvider(client, "https://example.org/contact")
    result = provider.lookup(layout, CancellationToken(), mode=FetchMode.ONLINE)
    record = result.candidates[0].record
    assert record.metadata.artist == "Album artist & Guest"
    assert record.metadata.genre == "Jazz; Fusion"
    assert record.tags[:2] == (("GENRE", "Jazz"), ("GENRE", "Fusion"))
    assert [t.title for t in record.tracks] == ["Lookup title 1", "Lookup title 2"]
    assert all(t.tags[0][0] == "MUSICBRAINZ_TRACKID" for t in record.tracks)
    offline = MusicBrainzProvider(client).lookup(
        layout, CancellationToken(), mode=FetchMode.OFFLINE
    )
    assert offline.candidates[0].record.content_hash == record.content_hash
    assert len(transport.requests) == 1
    assert transport.requests[0].minimum_interval >= 1
    assert "example.org" in transport.requests[0].user_agent
    includes = parse_qs(urlsplit(transport.requests[0].url).query)["inc"][0].split()
    # Disc ID lookup includes matching media/discs itself. Its live API rejects
    # the release/browse-only includes, despite the general lookup documentation.
    assert {"recordings", "artist-credits", "labels"} <= set(includes)
    assert not {"releases", "discids"} & set(includes)


@pytest.mark.parametrize(
    "change",
    [
        "wrong_id",
        "missing_track",
        "duplicate_position",
        "wrong_release_id",
        "malformed",
    ],
)
def test_bad_responses_are_not_cached(tmp_path: Path, change: str) -> None:
    layout = image_drive().layout
    transport = ScriptedTransport(MusicBrainzService(layout))
    body = json.loads(transport.answer.body)
    tracks = body["releases"][0]["media"][0]["tracks"]
    if change == "wrong_id":
        body["id"] = "other"
    elif change == "missing_track":
        tracks.pop()
    elif change == "duplicate_position":
        tracks[1]["position"] = 1
    elif change == "wrong_release_id":
        body["releases"][0]["id"] = "../../elsewhere"
    transport.answer.body = b"[" if change == "malformed" else json.dumps(body).encode()
    client = transport.client(tmp_path)
    with pytest.raises(ValueError):
        MusicBrainzProvider(client, "https://example.org").lookup(
            layout, CancellationToken(), mode=FetchMode.ONLINE
        )
    with pytest.raises(TransportError):
        MusicBrainzProvider(client).lookup(
            layout, CancellationToken(), mode=FetchMode.OFFLINE
        )


def test_artwork_selection_fetches_only_caa_endpoint_and_survives_offline(
    tmp_path: Path,
) -> None:
    transport = ScriptedTransport(MusicBrainzService(image_drive().layout))
    provider = CoverArtProvider(transport.client(tmp_path))
    choices = provider.choices(RELEASE, CancellationToken(), mode=FetchMode.ONLINE)
    assert len(transport.requests) == 1
    art = provider.fetch(choices[0], CancellationToken(), mode=FetchMode.ONLINE)
    assert art.data == png() and art.media_type == "image/png"
    assert (
        transport.requests[-1].url
        == f"https://coverartarchive.org/release/{RELEASE}/123-1200"
    )
    assert (
        provider.fetch(choices[0], CancellationToken(), mode=FetchMode.OFFLINE) == art
    )
    assert len(transport.requests) == 2
    with pytest.raises(ValueError):
        provider.fetch(
            replace(choices[0], identifier="../../bad"),
            CancellationToken(),
            mode=FetchMode.ONLINE,
        )


def test_artwork_rejects_truncated_and_oversized_images() -> None:
    with pytest.raises(ValueError):
        inspect_artwork(png()[:40])
    with pytest.raises(ValueError):
        inspect_artwork(b"x" * (16 * 1024 * 1024 + 1))
