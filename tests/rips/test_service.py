from pathlib import Path

import pytest
from fixtures.ctdb.repair.helpers import ORIGINAL, damage

from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.application.rips.prepare import prepare_rip
from openaudiocopy.application.rips.report import report_text
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.core.models.verification import VerificationStatus
from openaudiocopy.external.resources import FetchMode

from .helpers import client, image, read, wave_file


@pytest.mark.parametrize("tracks", (False, True))
def test_verify_repair_and_reopen(tmp_path: Path, tracks: bool) -> None:
    if tracks:
        data = damage()
        paths = (
            wave_file(tmp_path / "1.wav", data[: 20 * 2352]),
            wave_file(tmp_path / "2.wav", data[20 * 2352 :]),
        )
        request = RipInput(paths, tracks_confirmed=True)
    else:
        request = RipInput((image(tmp_path, damage()),))
    token = CancellationToken()
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(request)
    checked = service.check(identifier, FetchMode.ONLINE, token)
    assert checked is not None
    assert checked.result.ctdb.status == VerificationStatus.MISMATCH
    original_bytes = [f.source.path.read_bytes() for f in checked.plan.files]
    proposal = service.assess(identifier, 42, FetchMode.ONLINE, token)
    assert [f.source.path.read_bytes() for f in checked.plan.files] == original_bytes
    service.apply(identifier, proposal, FetchMode.OFFLINE, token)
    record = store.record(identifier)
    assert record["status"] == "Repaired", record
    assert record["report"]["ctdb"]["status"] == "Mismatched"
    assert record["report"]["repair"]["after"]["ctdb"]["status"] == "Verified"
    assert b"".join(read(f.source.path) for f in checked.plan.files) == ORIGINAL
    assert "Copy OK" not in report_text(record["report"])
    assert not list(tmp_path.glob(".oac-rip-repair-*"))
    store.close()
    store = RipStore(tmp_path / "jobs.sqlite3")
    assert store.record(identifier)["status"] == "Repaired"
    assert store.resume_publication(identifier, token)
    store.close()


def test_confirm_order_and_whole_sectors(tmp_path: Path) -> None:
    path = wave_file(tmp_path / "a.wav", ORIGINAL)
    with pytest.raises(ValueError, match="Confirm"):
        prepare_rip(RipInput((path,)), CancellationToken())
    wave_file(path, ORIGINAL[:-4])
    with pytest.raises(ValueError, match="whole CD sector"):
        prepare_rip(RipInput((path,), tracks_confirmed=True), CancellationToken())


def test_changed_inputs_are_not_reaccepted_after_restart(tmp_path: Path) -> None:
    cue = image(tmp_path, ORIGINAL)
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(RipInput((cue,)))
    service.check(identifier, FetchMode.ONLINE, CancellationToken())
    store.close()
    wave_file(tmp_path / "image.wav", damage())
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    with pytest.raises(ValueError, match="changed"):
        service.check(identifier, FetchMode.OFFLINE, CancellationToken())
    store.close()


def test_cancelled_verification_is_resumable(tmp_path: Path) -> None:
    cue = image(tmp_path, ORIGINAL)
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(RipInput((cue,)))
    token = CancellationToken()

    def progress(stage: str, done: int, total: int) -> None:
        if stage.startswith("Verifying"):
            token.cancel()

    with pytest.raises(JobCancelled):
        service.check(identifier, FetchMode.ONLINE, token, progress)
    assert store.record(identifier)["status"] == "Cancelled"
    store.close()
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    checked = service.check(identifier, FetchMode.OFFLINE, CancellationToken())
    assert (
        checked is not None
        and checked.result.ctdb.status == VerificationStatus.VERIFIED
    )
    store.close()
