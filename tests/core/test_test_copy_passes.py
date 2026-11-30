"""Test and Copy passes each read the disc through the ordinary job."""

from pathlib import Path

from extraction_jobs import start_job

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import SectorAddress
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import GeneratedPcm, VirtualDrive


def virtual_drive(sectors: int = 8) -> VirtualDrive:
    layout = DiscLayout(
        "work-verifier",
        (DiscTrack(1, SectorAddress(0), SectorAddress(sectors)),),
        SectorAddress(sectors),
    )
    return VirtualDrive(layout, GeneratedPcm())


def test_test_and_copy_each_issue_their_own_commands(tmp_path: Path) -> None:
    drive = virtual_drive()
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW),
        ),
        operation=ExtractionOperation.TEST_COPY,
    )
    result = start_job(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert {record.kind for record in result.tracks[0].passes} == {
        ReadPass.TEST,
        ReadPass.COPY,
    }
    # The eight-sector track is one block, read twice in each pass.
    assert [record.read_commands for record in result.tracks[0].passes] == [2, 2]
    assert all(record.independent for record in result.tracks[0].passes)
