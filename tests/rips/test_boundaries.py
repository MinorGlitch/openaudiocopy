from dataclasses import replace
from pathlib import Path

import pytest
from fixtures.ctdb.repair.helpers import ORIGINAL, damage

from openaudiocopy.application.rips.model import RipInput
from openaudiocopy.application.rips.prepare import prepare_rip
from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.core.control import CancellationToken, JobCancelled
from openaudiocopy.external.resources import FetchMode

from .helpers import client, image, read, wave_file


def test_noncompliant_cue_and_image_have_identical_verification(tmp_path: Path) -> None:
    cue = image(tmp_path, ORIGINAL)
    wave_file(tmp_path / "1.wav", ORIGINAL[: 20 * 2352])
    wave_file(tmp_path / "2.wav", ORIGINAL[20 * 2352 :])
    other = tmp_path / "tracks.cue"
    other.write_text(
        'FILE "1.wav" WAVE\n TRACK 01 AUDIO\n  INDEX 01 00:00:00\n'
        ' TRACK 02 AUDIO\n  INDEX 00 00:00:18\nFILE "2.wav" WAVE\n'
        "  INDEX 01 00:00:00\n"
    )
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    image_id, tracks_id = (store.add(RipInput((path,))) for path in (cue, other))
    first = service.check(image_id, FetchMode.ONLINE, CancellationToken())
    second = service.check(tracks_id, FetchMode.OFFLINE, CancellationToken())
    assert first is not None and second is not None
    for a, b in zip(first.result.tracks, second.result.tracks, strict=True):
        assert a.digest == b.digest
        assert replace(a.accuraterip, detail="") == replace(b.accuraterip, detail="")
    assert replace(first.result.ctdb, detail="") == replace(
        second.result.ctdb, detail=""
    )
    assert second.plan.layout.tracks[1].indices[0].position == 18
    store.close()


@pytest.mark.parametrize("declaration", ("PREGAP 00:00:02", "POSTGAP 00:00:02"))
def test_unstored_gap_is_not_manufactured(tmp_path: Path, declaration: str) -> None:
    cue = image(tmp_path, ORIGINAL)
    cue.write_text(
        cue.read_text().replace(" TRACK 02 AUDIO", f" TRACK 02 AUDIO\n  {declaration}")
    )
    with pytest.raises(ValueError, match="gaps that are not stored"):
        prepare_rip(RipInput((cue,)), CancellationToken())


def test_cancel_repair_keeps_original_and_allows_reassessment(tmp_path: Path) -> None:
    cue = image(tmp_path, damage())
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(RipInput((cue,)))
    proposal = service.assess(identifier, 42, FetchMode.ONLINE, CancellationToken())
    token = CancellationToken()

    def progress(stage: str, done: int, total: int) -> None:
        if stage.startswith("Repairing"):
            token.cancel()

    with pytest.raises(JobCancelled):
        service.apply(identifier, proposal, FetchMode.OFFLINE, token, progress)
    assert read(tmp_path / "image.wav") == damage()
    assert not list(tmp_path.glob(".oac-rip-repair-*"))
    assert store.record(identifier)["report"].get("repair") is None
    proposal = service.assess(identifier, 42, FetchMode.OFFLINE, CancellationToken())
    service.apply(identifier, proposal, FetchMode.OFFLINE, CancellationToken())
    assert read(tmp_path / "image.wav") == ORIGINAL
    store.close()


def test_changed_cue_at_publication_keeps_original_audio(tmp_path: Path) -> None:
    cue = image(tmp_path, damage())
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.add(RipInput((cue,)))
    proposal = service.assess(identifier, 42, FetchMode.ONLINE, CancellationToken())
    original_cue = cue.read_bytes()

    def progress(stage: str, done: int, total: int) -> None:
        if stage == "Replacing repaired files":
            cue.write_bytes(original_cue + b"REM Changed outside OAC\n")

    with pytest.raises(ValueError, match="layout file changed"):
        service.apply(
            identifier, proposal, FetchMode.OFFLINE, CancellationToken(), progress
        )
    assert read(tmp_path / "image.wav") == damage()
    assert store.record(identifier)["report"]["repair"]["status"] == "Prepared"
    cue.write_bytes(original_cue)
    service.check(identifier, FetchMode.OFFLINE, CancellationToken())
    assert read(tmp_path / "image.wav") == ORIGINAL
    store.close()


def test_failed_album_does_not_stop_the_batch(tmp_path: Path) -> None:
    cue = image(tmp_path, ORIGINAL)
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    absent = store.add(RipInput((tmp_path / "missing.cue",)))
    valid = store.add(RipInput((cue,)))
    service.check_many((absent, valid), FetchMode.ONLINE, CancellationToken())
    assert store.record(absent)["status"] == "Needs attention"
    assert store.record(valid)["status"] == "Checked"
    store.close()
