"""Test and Copy passes each read the disc through the ordinary job."""

import random
from dataclasses import replace
from pathlib import Path

from support.extraction_jobs import run_extraction

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.jobs.model import JobPhase, PassComparison
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.operation import ExtractionOperation, ReadPass
from openaudiocopy.core.models.recovery import (
    PositionSource,
    ReadMode,
    RecoveryQuality,
    SecureSettings,
)
from openaudiocopy.core.models.units import SampleFramePosition, SectorAddress
from openaudiocopy.core.planning.plan import ExtractionSettings, make_plan
from openaudiocopy.devices.virtual import (
    FaultKind,
    GeneratedPcm,
    MemoryPcm,
    ReadFault,
    VirtualDrive,
)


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
    result = run_extraction(plan, drive, CancellationToken())
    assert result.phase == JobPhase.COMPLETED, result.failure
    assert {record.kind for record in result.tracks[0].passes} == {
        ReadPass.TEST,
        ReadPass.COPY,
    }
    # The eight-sector track is one block, read twice in each pass.
    assert [record.read_commands for record in result.tracks[0].passes] == [2, 2]
    assert all(record.independent for record in result.tracks[0].passes)


def test_test_and_copy_of_a_track_after_silence_deliver_the_same_samples(
    tmp_path: Path,
) -> None:
    # A drive without accurate stream whose commands begin up to 120 frames
    # late in a cycle of seven. Sixteen trial reads average to another position
    # depending on where in the cycle they fall, so Test and Copy would each
    # place the audio after the silence a few frames apart.
    margin = 4
    silent_frames = (margin + 12) * 588 + 100
    audio = bytes(silent_frames * 4) + random.Random(2460).randbytes(
        (60 + 2 * margin) * 588 * 4 - silent_frames * 4
    )
    # The second track leaves room for guard sectors after the first.
    layout = DiscLayout(
        "silence-before-audio",
        (
            DiscTrack(1, SectorAddress(0), SectorAddress(40)),
            DiscTrack(2, SectorAddress(40), SectorAddress(60)),
        ),
        SectorAddress(60),
    )
    shifts = tuple(
        ReadFault(call, FaultKind.SHIFT, shift_frames=call % 7 * 20)
        for call in range(1, 1000)
    )
    drive = VirtualDrive(
        layout,
        MemoryPcm(audio, origin=SampleFramePosition(-margin * 588)),
        faults=shifts,
    )
    plan = make_plan(
        drive.info,
        drive.layout,
        [1],
        {},
        tmp_path,
        ExtractionSettings(
            read_mode=ReadMode.SECURE,
            secure=SecureSettings(quality=RecoveryQuality.LOW, align_reads=True),
            use_accuraterip=False,
            use_ctdb=False,
        ),
        operation=ExtractionOperation.TEST_COPY,
    )

    result = run_extraction(plan, drive, CancellationToken())

    assert result.phase == JobPhase.COMPLETED, result.failure
    (track,) = result.tracks
    tested, copied = track.passes
    assert track.comparison == PassComparison.MATCH
    assert tested.digest == copied.digest

    # The copy aligned its commands to the position the test took.
    assert tested.recovery.alignment is not None
    assert copied.recovery.alignment is not None
    (taken,) = tested.recovery.alignment.synchronisations
    (used,) = copied.recovery.alignment.synchronisations
    assert taken.source == PositionSource.TRIAL_READS
    assert used == replace(taken, source=PositionSource.EARLIER_POSITION)
    # Without the first read and the sixteen trial reads.
    assert copied.read_commands == tested.read_commands - 17
