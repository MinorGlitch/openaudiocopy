"""A value held by nine of sixteen rereads is delivered but not confirmed."""

import random
import wave
from pathlib import Path

import pytest

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassStatus
from openaudiocopy.core.jobs.runner import ExtractionJob
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import (
    ReadMode,
    RecoveryQuality,
    RecoveryStatus,
    SecureSettings,
)
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive


@pytest.mark.parametrize("quality", (RecoveryQuality.LOW, RecoveryQuality.MEDIUM))
def test_job_publishes_a_narrow_majority_as_suspicious_until_a_round_confirms_it(
    tmp_path: Path, quality: RecoveryQuality
) -> None:
    pcm = random.Random(1937).randbytes(5 * 2352)
    first = 4 * 588
    # Commands 1 and 2 are the ordinary reads, 3 to 18 the first round and 19
    # to 34 the second.
    faults = []
    for call in range(1, 35):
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
        "narrow-majority",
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
        secure=SecureSettings(quality=quality),
        use_accuraterip=False,
        use_ctdb=False,
    )
    plan = make_plan(drive.info, layout, [2], {}, tmp_path, settings)
    result = ExtractionJob(plan, drive, CancellationToken()).run()

    assert result.phase == JobPhase.COMPLETED, result.failure
    assert len(result.outputs) == 1
    with wave.open(str(result.outputs[0].path), "rb") as stream:
        actual = stream.readframes(stream.getnframes())
    copied = result.tracks[0].passes[0]
    assert copied.status == PassStatus.COMPLETE

    if quality == RecoveryQuality.LOW:
        # In the only round frame 100 is right in nine reads and frame 300 is
        # wrong in nine. Ten are needed, so both keep the more frequent value.
        expected = bytearray(pcm[first * 4 :])
        expected[300 * 4] ^= 1
        assert actual == bytes(expected)
        assert copied.recovery.status == RecoveryStatus.SUSPICIOUS
        assert copied.recovery.read_commands == 2 + 16
        assert copied.recovery.suspicious_ranges == (
            SampleRange(
                SampleFramePosition(first + 100), SampleFramePosition(first + 101)
            ),
            SampleRange(
                SampleFramePosition(first + 300), SampleFramePosition(first + 301)
            ),
        )
    else:
        # The second round reads frame 100 right sixteen times and frame 300
        # eleven times.
        assert actual == pcm[first * 4 :]
        assert copied.recovery.status == RecoveryStatus.RECOVERED
        assert copied.recovery.read_commands == 2 + 32
        assert not copied.recovery.suspicious_ranges
