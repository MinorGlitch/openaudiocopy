"""Recovery records use the shared bounded, validated cache."""

from dataclasses import replace
from pathlib import Path

import pytest
from support.ctdb_repair import RECOVERY, recovery
from support.http import ScriptedTransport

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.repair.ctdb.records import LANES
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response, TransportError
from openaudiocopy.external.resources import FetchMode, ResourceClient


def test_published_parity_host_and_offline_reuse(tmp_path: Path) -> None:
    transport = ScriptedTransport(Response(200, RECOVERY))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache"))
    )
    expected = recovery()
    for mode in (FetchMode.ONLINE, FetchMode.OFFLINE):
        assert provider.recovery(expected.entry, CancellationToken(), mode) == expected
    assert len(transport.requests) == 1
    assert transport.requests[0].url == "http://p.cuetools.net/42"


@pytest.mark.parametrize(
    "url",
    [
        "https://unrelated.example/42",
        "http://localhost/42",
        "https://user@db.cue.tools/42",
        "ftp://db.cue.tools/42",
        "https://p.cuetools.net:444/42",
        "http://p.cuetools.net/42#bad",
    ],
)
def test_recovery_address_is_restricted(tmp_path: Path, url: str) -> None:
    transport = ScriptedTransport(Response(200, RECOVERY))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache"))
    )
    with pytest.raises(ValueError):
        provider.recovery(
            replace(recovery().entry, recovery_url=url), CancellationToken()
        )
    assert not transport.requests


def test_official_parity_host_can_be_cached_and_reused_offline(tmp_path: Path) -> None:
    transport = ScriptedTransport(Response(200, RECOVERY))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    entry = recovery().entry
    online = provider.recovery(entry, CancellationToken())
    assert transport.requests[0].url == "http://p.cuetools.net/42"
    assert not transport.requests[0].redirect_hosts
    offline = provider.recovery(entry, CancellationToken(), FetchMode.OFFLINE)
    assert offline == online
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    "address",
    [
        "http://127.0.0.1/42",
        "https://p.cuetools.net.evil.invalid/42",
        "https://p.cuetools.net:444/42",
        "http://p.cuetools.net:443/42",
        "https://db.cue.tools@evil.invalid/42",
        "https://user:pass@db.cue.tools/42",
        "file:///tmp/parity",
        "ftp://db.cue.tools/42",
        "https://db.cue.tools/42#fragment",
    ],
)
def test_response_cannot_redirect_recovery_outside_provider_policy(
    tmp_path: Path, address: str
) -> None:
    transport = ScriptedTransport(Response(200, RECOVERY))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    with pytest.raises(ValueError):
        provider.recovery(
            replace(recovery().entry, recovery_url=address), CancellationToken()
        )
    assert not transport.requests


def test_wrong_signature_is_not_cached_as_usable_recovery(tmp_path: Path) -> None:
    changed = bytearray(RECOVERY)
    changed[0] ^= 1
    transport = ScriptedTransport(Response(200, bytes(changed)))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    entry = recovery().entry
    with pytest.raises(ValueError, match="signature"):
        provider.recovery(entry, CancellationToken())
    with pytest.raises(TransportError, match="No usable cached"):
        provider.recovery(entry, CancellationToken(), FetchMode.OFFLINE)
    assert len(transport.requests) == 1


@pytest.mark.parametrize("count", [4, 8, 16, 32, 256])
def test_advertised_recovery_plane_counts_are_framed_exactly(
    tmp_path: Path, count: int
) -> None:
    data = (RECOVERY + bytes(LANES * 256 * 2))[: LANES * count * 2]
    transport = ScriptedTransport(Response(200, data))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache.sqlite"))
    )
    entry = replace(
        recovery().entry,
        syndrome=recovery().entry.syndrome[: min(count, 16)],
        recovery_symbols=count,
    )
    record = provider.recovery(entry, CancellationToken())
    assert record.column(0) == entry.syndrome
    assert len(record.planes) == min(count, 16)
