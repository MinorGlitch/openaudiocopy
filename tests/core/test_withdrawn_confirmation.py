"""Later tied reads cannot complete a job using an earlier partial majority."""

import random
import wave
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import ReadMode, RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import SectorAddress, SectorCount
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive


@pytest.mark.parametrize("quality", (RecoveryQuality.MEDIUM, RecoveryQuality.HIGH))
def test_job_withdraws_an_earlier_majority_before_publishing(
    tmp_path: Path, quality: RecoveryQuality
) -> None:
    pcm = random.Random(1937).randbytes(5 * 2352)
    first = 4 * 588
    faults = []
    for call in range(1, 33):
        damaged = []
        if call <= 16 and call % 2 == 1:
            damaged.append(first + 100)
        if call <= 9 or 17 <= call <= 23:
            damaged.append(first + 300)
        if damaged:
            faults.append(
                ReadFault(
                    call,
                    FaultKind.CORRUPT,
                    corrupt_frames=tuple(damaged),
                    disc_relative=True,
                )
            )

    layout = DiscLayout(
        "withdrawn-confirmation",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(4)),
            DiscTrack(2, SectorAddress(4), SectorAddress(5)),
        ),
        SectorAddress(5),
    )
    drive = VirtualDrive(layout, MemoryPcm(pcm), faults=tuple(faults))
    settings = ExtractionSettings(
        read_sectors=SectorCount(1),
        read_mode=ReadMode.SECURE,
        secure=SecureSettings(quality=quality, align_reads=False),
        use_accuraterip=False,
        use_ctdb=False,
    )
    plan = make_plan(drive.info, layout, [2], {}, tmp_path, settings)
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    # At16, frame300 has a wrong 9/16 majority; frame100 remains tied. At32,
    # frame100 resolves but frame300 is tied. Neither check supports a full file.
    if quality == RecoveryQuality.MEDIUM:
        assert not result.outputs
        assert not list(tmp_path.glob("*.wav"))
    else:
        assert len(result.outputs) == 1
        with wave.open(str(result.outputs[0].path), "rb") as stream:
            actual = stream.readframes(stream.getnframes())
        assert actual == pcm[first * 4 :]
