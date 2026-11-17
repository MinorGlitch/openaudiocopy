"""Confirmed alternate pressings cover only the windows actually compared."""

import hashlib
import struct
from pathlib import Path

import pytest
from core.test_accuraterip_extraction import TOTAL, disc, pcm
from core.test_pressing_extraction import response

from openaudiocopy.application.recovery.candidates import CandidateAudio
from openaudiocopy.application.recovery.verification import _accuraterip
from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.units import SampleFramePosition, SampleRange
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.repair.model import RepairAudio
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive
from openaudiocopy.external.resources import FetchMode


@pytest.mark.parametrize(
    "uncertain,accepted", [(20000, True), (3000, False), (TOTAL - 1, False)]
)
def test_candidate_recovery_uses_the_shifted_window(
    tmp_path: Path, uncertain: int, accepted: bool
) -> None:
    drive = disc()
    database = tmp_path / "accuraterip.bin"
    database.write_bytes(response((113,)))
    plan = make_plan(
        drive.info, drive.layout, [1, 2, 3], {}, tmp_path, accuraterip_file=database
    )
    data = pcm(0, TOTAL)
    path = tmp_path / "candidate.pcm"
    path.write_bytes(data)
    candidate = CandidateAudio(
        source=RepairAudio(
            path,
            SampleRange(SampleFramePosition(0), SampleFramePosition(TOTAL)),
            hashlib.sha256(data).hexdigest(),
            (),
        ),
        uncertain=(
            SampleRange(
                SampleFramePosition(uncertain), SampleFramePosition(uncertain + 1)
            ),
        ),
        erasures=(),
        warnings=(),
        reads=(),
    )
    result = _accuraterip(plan, candidate, None, FetchMode.OFFLINE, CancellationToken())
    assert (result is not None) == accepted
    if result is not None:
        assert result.coverage[0].start == 2939 + 113
        assert result.coverage[-1].end == TOTAL - 2940 + 113
        assert all(
            r.status == "Mismatched" and r.pressing_verified
            for _, r in result.accuraterip
        )


def test_search_rereads_do_not_invalidate_retained_repair_audio(tmp_path: Path) -> None:
    from fixtures.ctdb.repair.helpers import ORIGINAL
    from fixtures.ctdb.repair.helpers import drive as repair_drive
    from fixtures.ctdb.repair.helpers import response as ctdb_response

    drive = VirtualDrive(
        repair_drive().layout,
        MemoryPcm(ORIGINAL),
        faults=(
            ReadFault(
                1, FaultKind.CORRUPT, corrupt_frames=(19 * 588,), disc_relative=True
            ),
        ),
    )
    identity = disc_id(drive.layout)
    ar = tmp_path / "accuraterip.bin"
    ar.write_bytes(
        struct.pack("<BIII", identity.tracks, identity.id1, identity.id2, identity.cddb)
        + struct.pack("<BII", 9, 12345, 0) * identity.tracks
    )
    ctdb = tmp_path / "ctdb.xml"
    ctdb.write_bytes(ctdb_response())
    plan = make_plan(
        drive.info,
        drive.layout,
        [1, 2],
        {},
        tmp_path,
        ExtractionSettings(use_ctdb=True, allow_ctdb_repair=True),
        accuraterip_file=ar,
        ctdb_file=ctdb,
    )
    result = ExtractionJob(plan, drive, CancellationToken()).run()
    assert result.phase == "Completed"
    assert result.ctdb[0].status == "Mismatched"
    assert result.repair_audio is not None
    retained = result.repair_audio.path.read_bytes()
    assert retained[: 19 * 2352] == ORIGINAL[: 19 * 2352]
    assert retained[19 * 2352 : 19 * 2352 + 4] != ORIGINAL[19 * 2352 : 19 * 2352 + 4]
    assert retained[19 * 2352 + 4 :] == ORIGINAL[19 * 2352 + 4 :]
