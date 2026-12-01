"""CTDB query isolation, strict parsing, cache and cancellation behavior."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from support.ctdb import RESPONSE_WITH_METADATA, drive, response
from support.extraction_jobs import run_extraction
from support.http import Answer, ScriptedTransport

from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.disc import DiscLayout, DiscSession, DiscTrack, TrackKind
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response, TransportError
from openaudiocopy.external.resources import FetchMode, ResourceClient


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (Response(200, response()), LookupStatus.AVAILABLE),
        (Response(404, b""), LookupStatus.ABSENT),
        (Response(503, b""), LookupStatus.UNAVAILABLE),
        (Response(200, b""), LookupStatus.INVALID),
        (TransportError("timeout"), LookupStatus.UNAVAILABLE),
    ],
)
def test_lookup_states_and_read_only_query(
    tmp_path: Path, body: Response | Exception, status: LookupStatus
) -> None:
    transport = ScriptedTransport(body)
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    result = provider.lookup(drive().layout, CancellationToken())
    assert result.status == status
    url = urlsplit(transport.requests[0].url)
    assert url.scheme == "https" and url.hostname == "db.cue.tools"
    assert url.path == "/lookup2.php"
    assert parse_qs(url.query) == {
        "version": ["3"],
        "ctdb": ["1"],
        "fuzzy": ["0"],
        "metadata": ["none"],
        "toc": ["0:20:83"],
    }


def cd_extra() -> DiscLayout:
    audio = drive().layout
    return DiscLayout(
        "cd-extra",
        (
            *audio.tracks,
            DiscTrack(
                3, SectorAddress(11483), SectorAddress(11600), kind=TrackKind.DATA
            ),
        ),
        SectorAddress(11600),
        (
            DiscSession(1, 1, 2, SectorAddress(83)),
            DiscSession(2, 3, 3, SectorAddress(11600)),
        ),
    )


def mixed_mode() -> DiscLayout:
    audio = drive().layout
    shift = 500
    return DiscLayout(
        "mixed-mode",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(shift), kind=TrackKind.DATA),
            *(
                DiscTrack(
                    track.number + 1,
                    SectorAddress(track.start + shift),
                    SectorAddress(track.end + shift),
                )
                for track in audio.tracks
            ),
        ),
        SectorAddress(audio.lead_out + shift),
    )


@pytest.mark.parametrize(
    ("layout", "toc"),
    [
        (cd_extra(), "0:20:-11483:11600"),
        (mixed_mode(), "-0:500:520:583"),
        (drive(1).layout, "3:23:83"),
    ],
    ids=["cd-extra", "mixed-mode", "hidden-track"],
)
def test_lookup_sends_the_whole_toc_as_cuetools_does(
    tmp_path: Path, layout: DiscLayout, toc: str
) -> None:
    # The database publishes an entry under the TOC it was submitted with.
    published = response().replace(b'toc="0:20:83"', f'toc="{toc}"'.encode())
    transport = ScriptedTransport(Response(200, published))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )

    result = provider.lookup(layout, CancellationToken())

    (request,) = transport.requests
    assert parse_qs(urlsplit(request.url).query)["toc"] == [toc]
    assert result.status == LookupStatus.AVAILABLE, result.detail


def test_invalid_refresh_does_not_destroy_offline_snapshot(tmp_path: Path) -> None:
    transport = ScriptedTransport(Response(200, response()))
    now = [100.0]
    provider = CTDBProvider(
        ResourceClient(
            transport, ResponseCache(tmp_path / "cache.sqlite"), lambda: now[0]
        )
    )
    layout = drive().layout
    initial = provider.lookup(layout, CancellationToken())
    now[0] += 86401
    transport.answer = Response(200, b"invalid")
    assert (
        provider.lookup(layout, CancellationToken(), FetchMode.REFRESH).status
        == LookupStatus.INVALID
    )
    cached = provider.lookup(layout, CancellationToken(), FetchMode.OFFLINE)
    assert cached.database == initial.database and "expired" in cached.detail
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        provider.lookup(layout, cancel, FetchMode.OFFLINE)


def test_application_looks_up_once_and_does_not_require_accuraterip(
    tmp_path: Path,
) -> None:
    source = drive()
    transport = ScriptedTransport(Response(200, response()))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=True),
    )
    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        provider=None,
        mode=FetchMode.ONLINE,
        ctdb_provider=provider,
    )
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.VERIFIED
    assert len(transport.requests) == 1


def test_partial_selection_does_not_query_service(tmp_path: Path) -> None:
    source = drive()
    transport = ScriptedTransport(Response(200, response()))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    plan = make_plan(
        source.info, source.layout, [1], {}, tmp_path, ExtractionSettings(use_ctdb=True)
    )
    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        provider=None,
        mode=FetchMode.ONLINE,
        ctdb_provider=provider,
    )
    assert not transport.requests
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE


@pytest.mark.parametrize("source_kind", ["online", "cached", "local"])
def test_server_metadata_survives_lookup_cache_and_saved_xml(
    tmp_path: Path, source_kind: str
) -> None:
    source = drive()
    transport: ScriptedTransport[Answer] = ScriptedTransport(
        Response(200, RESPONSE_WITH_METADATA)
    )
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    mode = FetchMode.ONLINE
    local_file = None
    if source_kind == "cached":
        lookup = provider.lookup(source.layout, CancellationToken())
        assert lookup.status == LookupStatus.AVAILABLE
        mode = FetchMode.OFFLINE
        transport.answer = AssertionError("Offline extraction must use cached XML")
    elif source_kind == "local":
        local_file = tmp_path / "ctdb.xml"
        local_file.write_bytes(RESPONSE_WITH_METADATA)
        transport.answer = AssertionError("Saved XML must bypass the online provider")

    plan = make_plan(
        source.info,
        source.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_accuraterip=False, use_ctdb=True),
        operation=ExtractionOperation.TEST_COPY,
        ctdb_file=local_file,
    )
    result = run_extraction(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        provider=None,
        mode=mode,
        ctdb_provider=provider,
    )
    assert result.phase == JobPhase.COMPLETED
    assert len(result.ctdb) == 2
    assert all(item.status == VerificationStatus.VERIFIED for item in result.ctdb)
    assert all(item.matches[0].entry_id == 42 for item in result.ctdb)
    assert len(transport.requests) == (0 if source_kind == "local" else 1)
