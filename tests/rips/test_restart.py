import os
import subprocess
import sys
from pathlib import Path

import pytest
from support.ctdb_repair import ORIGINAL, damage
from support.rips import client, read, wave_file

from openaudiocopy.application.rips.service import RipService
from openaudiocopy.application.rips.store import RipStore
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.external.resources import FetchMode


@pytest.mark.process
@pytest.mark.parametrize(
    "stage", ("staging", "registered", "first-file", "committed", "cleanup")
)
def test_process_interruption_reuses_publication_journal(
    tmp_path: Path, stage: str
) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        (str(Path("src").resolve()), str(Path("tests").resolve()))
    )
    result = subprocess.run(
        [sys.executable, "-m", "rips.restart_child", str(tmp_path), stage],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 71, result.stdout + result.stderr
    store = RipStore(tmp_path / "jobs.sqlite3")
    service = RipService(store, client(tmp_path))
    identifier = store.records()[0]["id"]
    token = CancellationToken()
    if stage == "staging":
        assert read(tmp_path / "1.wav") + read(tmp_path / "2.wav") == damage()
        proposal = service.assess(identifier, 42, FetchMode.OFFLINE, token)
        service.apply(identifier, proposal, FetchMode.OFFLINE, token)
    else:
        assert service.check(identifier, FetchMode.OFFLINE, token) is None
    assert read(tmp_path / "1.wav") + read(tmp_path / "2.wav") == ORIGINAL
    assert store.record(identifier)["status"] == "Repaired"
    assert store.record(identifier)["report"]["repair"]["status"] == "Published"
    assert not list(tmp_path.glob(".oac-rip-repair-*"))
    # Repeated resumes are safe, but cannot attest to a subsequently changed file.
    assert service.check(identifier, FetchMode.OFFLINE, token) is None
    wave_file(tmp_path / "1.wav", damage()[: 20 * 2352])
    with pytest.raises(ValueError, match="changed"):
        service.check(identifier, FetchMode.OFFLINE, token)
    assert store.record(identifier)["status"] == "Needs attention"
    store.close()
