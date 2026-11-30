"""Retained repair audio holds the delivered Copy samples, not search rereads."""

import struct
from pathlib import Path

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.core.verification.accuraterip.disc import disc_id
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive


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
