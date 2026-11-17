"""GNUDB protocol mapping, bounded requests and cached offline lookups."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack, TrackKind
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.gnudb.parser import parse_candidate
from openaudiocopy.external.gnudb.protocol import (
    MAX_FIELD_CHARS,
    Match,
    parse_matches,
    query_command,
)
from openaudiocopy.external.gnudb.provider import GnuDbProvider
from openaudiocopy.external.http import Request, Response, TransportError
from openaudiocopy.external.resources import FetchMode, ResourceClient
from openaudiocopy.metadata.errors import MetadataConfigurationError

RELEASE = "11111111-1111-4111-8111-111111111111"
SECOND_RELEASE = "22222222-2222-4222-8222-222222222222"
MATCH = Match("data", "abcdef89", "Various / Сборник", exact=True)
ENTRY = f"""210 data abcdef89 CD database entry follows
# xmcd
# Track frame offsets:
# 150
# 15150
#
# Disc length: 402 seconds
# Artid: {RELEASE}
# Artid: {SECOND_RELEASE}
# Cover: https://untrusted.invalid/cover.png
DISCID=04019002
DTITLE=Various / Сборник
DYEAR=2005
DGENRE=Jazz
TTITLE0=First Artist / First 
TTITLE0=Track
TTITLE1=Second Artist / Second Track
EXTD=Notes\\
EXTD=nSecond line
EXTT0=Credit
EXTT1=
PLAYORDER=
.
""".encode()


def disc(*, data_session: bool = False) -> DiscLayout:
    tracks = (
        DiscTrack(1, SectorAddress(0), SectorAddress(15000)),
        DiscTrack(2, SectorAddress(15000), SectorAddress(30000)),
    )
    if data_session:
        return DiscLayout(
            media_id="mixed",
            tracks=tracks
            + (
                DiscTrack(
                    3,
                    SectorAddress(41400),
                    SectorAddress(45000),
                    kind=TrackKind.DATA,
                ),
            ),
            lead_out=SectorAddress(45000),
            sessions=(
                DiscSession(1, 1, 2, SectorAddress(30000)),
                DiscSession(2, 3, 3, SectorAddress(45000)),
            ),
        )
    return DiscLayout(media_id="audio", tracks=tracks, lead_out=SectorAddress(30000))


class Transport:
    def __init__(self, query: bytes = b"200 data abcdef89 Various / Sample\n") -> None:
        self.query = query
        self.entry = ENTRY
        self.requests: list[Request] = []
        self.cancel_after_query = False

    def send(self, request: Request, cancel: CancellationToken) -> Response:
        cancel.check()
        self.requests.append(request)
        command = parse_qs(urlsplit(request.url).query)["cmd"][0]
        if command.startswith("cddb query "):
            if self.cancel_after_query:
                cancel.cancel()
            return Response(200, self.query)
        assert command == "cddb read data abcdef89"
        return Response(200, self.entry)

    def client(self, path: Path) -> ResourceClient:
        return ResourceClient(self, ResponseCache(path / "cache.sqlite3"))


def test_query_and_read_use_server_identifier_and_cache_without_contact(
    tmp_path: Path,
) -> None:
    transport = Transport()
    client = transport.client(tmp_path)
    provider = GnuDbProvider(client, "developer@example.org")
    result = provider.lookup(disc(), CancellationToken(), mode=FetchMode.ONLINE)
    record = result.candidates[0].record

    assert query_command(disc()) == "cddb query 06019002 2 150 15150 402"
    query = parse_qs(urlsplit(transport.requests[0].url).query)
    assert query["hello"] == ["developer example.org OpenAudioCopy 0.1"]
    assert query["proto"] == ["6"]
    read = parse_qs(urlsplit(transport.requests[1].url).query)
    assert read["cmd"] == ["cddb read data abcdef89"]
    assert all(request.minimum_interval >= 1.0 for request in transport.requests)
    assert record.metadata.title == "Сборник"
    assert record.metadata.various_artists is True
    assert record.metadata.extended == "Notes\nSecond line"
    assert record.tags == (("GENRE", "Jazz"),)
    assert [t.title for t in record.tracks] == ["First Track", "Second Track"]
    assert [t.artist for t in record.tracks] == ["First Artist", "Second Artist"]
    assert [t.start for t in record.tracks] == [0, 15000]
    assert [t.duration for t in record.tracks] == [15000, 15000]
    assert [s.identifier for s in result.candidates[0].artwork_sources] == [
        RELEASE,
        SECOND_RELEASE,
    ]
    assert all(
        s.provider == "coverartarchive" for s in result.candidates[0].artwork_sources
    )
    assert not any("untrusted" in request.url for request in transport.requests)

    cached = GnuDbProvider(client).lookup(
        disc(), CancellationToken(), mode=FetchMode.OFFLINE
    )
    assert cached.candidates[0].record.content_hash == record.content_hash
    assert len(transport.requests) == 2
    assert b"developer" not in (tmp_path / "cache.sqlite3").read_bytes()


def test_mixed_mode_query_includes_data_without_extending_audio_geometry() -> None:
    layout = disc(data_session=True)
    assert query_command(layout).endswith(" 3 150 15150 41550 602")
    entry = ENTRY.replace(b"PLAYORDER=", b"TTITLE2=Data\nPLAYORDER=")
    candidate = parse_candidate(entry, layout, MATCH)
    assert candidate is not None
    assert [t.number for t in candidate.record.tracks] == [1, 2]
    assert candidate.record.tracks[-1].duration == 15000
    assert candidate.record.lead_out == 30000


@pytest.mark.parametrize("code", [210, 211])
def test_multiple_matches_preserve_exactness_and_deduplicate(code: int) -> None:
    matches = parse_matches(
        f"{code} Found matches\n"
        "data abcdef89 Artist / Album\n"
        "rock 12345678 Other / Edition\n"
        "data abcdef89 Artist / Album\n.\n".encode()
    )
    assert len(matches) == 2
    assert all(match.exact == (code == 210) for match in matches)
    candidate = parse_candidate(ENTRY, disc(), matches[0])
    assert candidate is not None
    assert bool(candidate.description) == (code == 211)


@pytest.mark.parametrize(
    "data",
    [
        b"210 matches\ndata abcdef89 Title\n",
        b"200 ../../bad abcdef89 Title\n",
        b"200 data abcdef89 Title\nextra\n",
        b"200 data abcdef89\n",
        b"202 absent\nextra\n",
        b"200 data abcdef89 bad\x00title\n",
        b"210 matches\n" + b"data abcdef89 Title\n" * 101 + b".\n",
        b"200 data abcdef89 " + b"x" * (MAX_FIELD_CHARS + 1),
        b"200 data abcdef89 \xff\n",
    ],
)
def test_invalid_queries_are_rejected(data: bytes) -> None:
    with pytest.raises(ValueError):
        parse_matches(data)


@pytest.mark.parametrize(
    "data",
    [
        ENTRY.replace(b"210 data abcdef89", b"210 rock abcdef89"),
        ENTRY.replace(b"210 data abcdef89", b"210 data 12345678"),
        ENTRY.replace(b"TTITLE1=Second Artist / Second Track\n", b""),
        ENTRY.replace(b"TTITLE1=", b"TTITLE3="),
        ENTRY.replace(b"EXTT1=", b"EXTT999="),
        ENTRY.replace(b"DISCID=04019002", b"DISCID=invalid"),
        ENTRY.replace(b".\n", b""),
        ENTRY.replace(RELEASE.encode(), b"../../bad"),
        ENTRY.replace(b"PLAYORDER=", b"TTITLE0=" + b"x" * MAX_FIELD_CHARS),
    ],
)
def test_invalid_entries_are_rejected_before_caching(
    tmp_path: Path, data: bytes
) -> None:
    transport = Transport()
    transport.entry = data
    client = transport.client(tmp_path)
    with pytest.raises(ValueError):
        GnuDbProvider(client, "test@example.org").lookup(
            disc(), CancellationToken(), mode=FetchMode.ONLINE
        )
    with pytest.raises(TransportError):
        GnuDbProvider(client).lookup(
            disc(), CancellationToken(), mode=FetchMode.OFFLINE
        )


@pytest.mark.parametrize("data", [b"429 Too many requests\n", b"403 Corrupt entry\n"])
def test_provider_errors_do_not_mean_an_absent_disc(data: bytes) -> None:
    with pytest.raises(TransportError):
        parse_matches(data)


def test_absent_and_removed_records() -> None:
    assert parse_matches(b"202 No match found\n") == ()
    assert parse_candidate(b"401 data abcdef89 No entry\n", disc(), MATCH) is None


def test_lookup_requires_contact_and_cancellation_stops_before_read(
    tmp_path: Path,
) -> None:
    transport = Transport()
    client = transport.client(tmp_path)
    with pytest.raises(MetadataConfigurationError):
        GnuDbProvider(client).lookup(disc(), CancellationToken(), mode=FetchMode.ONLINE)
    assert not transport.requests
    transport.cancel_after_query = True
    with pytest.raises(JobCancelled):
        GnuDbProvider(client, "test@example.org").lookup(
            disc(), CancellationToken(), mode=FetchMode.ONLINE
        )
    assert len(transport.requests) == 1
