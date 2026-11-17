from pathlib import Path

import pytest

from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.application.rips.report import report_text
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.demo.catalog import Scenario, album_by_key
from openaudiocopy.demo.rips import create_rip
from openaudiocopy.demo.workspace import open_workspace
from openaudiocopy.external.http import HttpxTransport
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize("scenario", (Scenario.CLEAN, Scenario.OTHER_PRESSING))
@pytest.mark.parametrize("damaged", (False, True))
def test_virtual_saved_rip_is_verified_and_repaired_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damaged: bool, scenario: Scenario
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Public network was contacted")

    monkeypatch.setattr(HttpxTransport, "send", forbidden)
    album = album_by_key("quick")
    workspace = open_workspace(tmp_path / "demo", album, scenario)
    token = CancellationToken()
    request = create_rip(album, tmp_path / "audio", token, damaged=damaged)
    assert isinstance(request, RipInput)
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, workspace.resources)
    identifier = store.add(request)
    result = service.check(identifier, FetchMode.OFFLINE, token)
    assert result is not None
    assert result.result.ctdb.status == ("Mismatched" if damaged else "Verified")
    for track in result.result.tracks[1:]:
        if scenario == Scenario.CLEAN:
            assert track.accuraterip.status == "Verified"
        else:
            search = track.accuraterip.pressings
            assert track.accuraterip.display_status == "Verified at offset"
            assert search is not None and search.complete
            assert [(m.offset_frames, m.confidence) for m in search.matches] == [
                (-113, 7),
                (47, 12),
            ]
    if damaged:
        reference = store.record(identifier)["references"][0]["id"]
        proposal = service.assess(identifier, reference, FetchMode.OFFLINE, token)
        service.apply(identifier, proposal, FetchMode.OFFLINE, token)
        after = store.record(identifier)["report"]["repair"]["after"]
        assert after["ctdb"]["status"] == "Verified"
        if scenario == Scenario.CLEAN:
            assert all(
                t["accuraterip"]["status"] == "Verified" for t in after["tracks"]
            )
        else:
            assert all(
                t["accuraterip"]["pressings"]["matches"] for t in after["tracks"]
            )
    record = store.record(identifier)
    store.close()
    store = RipStore(tmp_path / "jobs.sqlite3")
    assert store.record(identifier)["report"] == record["report"]
    if scenario == Scenario.OTHER_PRESSING:
        text = report_text(record["report"])
        assert "Verified at offset" in text
        assert "-113" in text and "+47" in text
    store.close()
