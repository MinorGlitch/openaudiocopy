"""CTDB query isolation, strict parsing, cache and cancellation contracts."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fixtures.ctdb.helpers import RESPONSE_WITH_METADATA, drive, response

from openaudiocopy.application.extraction import extract
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.operation import ExtractionOperation
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.ctdb.disc import disc_geometry
from openaudiocopy.core.verification.lookup import LookupStatus
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response, TransportError
from openaudiocopy.external.resources import FetchMode, ResourceClient

from .test_accuraterip_provider import Transport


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
    transport = Transport(body)
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    result = provider.lookup(disc_geometry(drive().layout), CancellationToken())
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


def test_invalid_refresh_does_not_destroy_offline_snapshot(tmp_path: Path) -> None:
    transport = Transport(Response(200, response()))
    now = [100.0]
    provider = CTDBProvider(
        ResourceClient(
            transport, ResponseCache(tmp_path / "cache.sqlite"), lambda: now[0]
        )
    )
    disc = disc_geometry(drive().layout)
    initial = provider.lookup(disc, CancellationToken())
    now[0] += 86401
    transport.response = Response(200, b"invalid")
    assert (
        provider.lookup(disc, CancellationToken(), FetchMode.REFRESH).status
        == LookupStatus.INVALID
    )
    cached = provider.lookup(disc, CancellationToken(), FetchMode.OFFLINE)
    assert cached.database == initial.database and "expired" in cached.detail
    cancel = CancellationToken()
    cancel.cancel()
    with pytest.raises(JobCancelled):
        provider.lookup(disc, cancel, FetchMode.OFFLINE)


def test_application_looks_up_once_and_does_not_require_accuraterip(
    tmp_path: Path,
) -> None:
    source = drive()
    transport = Transport(Response(200, response()))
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
    result = extract(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        None,
        FetchMode.ONLINE,
        ctdb_provider=provider,
    )
    assert result.phase == JobPhase.COMPLETED
    assert result.ctdb[0].status == VerificationStatus.VERIFIED
    assert len(transport.requests) == 1


def test_partial_selection_does_not_query_service(tmp_path: Path) -> None:
    source = drive()
    transport = Transport(Response(200, response()))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    plan = make_plan(
        source.info, source.layout, [1], {}, tmp_path, ExtractionSettings(use_ctdb=True)
    )
    result = extract(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        None,
        FetchMode.ONLINE,
        ctdb_provider=provider,
    )
    assert not transport.requests
    assert result.ctdb[0].status == VerificationStatus.INCOMPLETE


@pytest.mark.parametrize("source_kind", ["online", "cached", "local"])
def test_server_metadata_survives_lookup_cache_and_saved_xml(
    tmp_path: Path, source_kind: str
) -> None:
    source = drive()
    transport = Transport(Response(200, RESPONSE_WITH_METADATA))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    mode = FetchMode.ONLINE
    local_file = None
    if source_kind == "cached":
        lookup = provider.lookup(disc_geometry(source.layout), CancellationToken())
        assert lookup.status == LookupStatus.AVAILABLE
        mode = FetchMode.OFFLINE
        transport.response = AssertionError("Offline extraction must use cached XML")
    elif source_kind == "local":
        local_file = tmp_path / "ctdb.xml"
        local_file.write_bytes(RESPONSE_WITH_METADATA)
        transport.response = AssertionError("Saved XML must bypass the online provider")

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
    result = extract(
        plan,
        source,
        CancellationToken(),
        lambda _: None,
        None,
        mode,
        ctdb_provider=provider,
    )
    assert result.phase == JobPhase.COMPLETED
    assert len(result.ctdb) == 2
    assert all(item.status == VerificationStatus.VERIFIED for item in result.ctdb)
    assert all(item.matches[0].entry_id == 42 for item in result.ctdb)
    assert len(transport.requests) == (0 if source_kind == "local" else 1)
