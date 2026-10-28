"""Recovery records use the shared bounded, validated cache."""

from dataclasses import replace
from pathlib import Path

import pytest
from fixtures.ctdb.repair.helpers import RECOVERY, recovery

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.cache import ResponseCache
from openaudiocopy.external.ctdb.provider import CTDBProvider
from openaudiocopy.external.http import Response
from openaudiocopy.external.resources import FetchMode, ResourceClient

from .test_accuraterip_provider import Transport


def test_published_parity_host_and_offline_reuse(tmp_path: Path) -> None:
    transport = Transport(Response(200, RECOVERY))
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
    transport = Transport(Response(200, RECOVERY))
    provider = CTDBProvider(
        ResourceClient(transport, ResponseCache(tmp_path / "cache"))
    )
    with pytest.raises(ValueError):
        provider.recovery(
            replace(recovery().entry, recovery_url=url), CancellationToken()
        )
    assert not transport.requests
