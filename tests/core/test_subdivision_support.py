"""Insufficient inherited support must not recursively collapse read sizes."""

import random

import pytest
from core.test_secure_alignment_and_windows import TransformSession

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import RecoveryQuality, SecureSettings
from openaudiocopy.core.models.units import (
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import FaultKind, MemoryPcm, ReadFault, VirtualDrive


@pytest.mark.parametrize("packet_sectors", (14, 30, 62))
@pytest.mark.parametrize("initial_originals", (3, 4))
@pytest.mark.parametrize("flagged_frames", (1, 588))
def test_one_parent_read_error_does_not_collapse_under_supported_children(
    packet_sectors: int, initial_originals: int, flagged_frames: int
) -> None:
    layout = DiscLayout(
        "subdivision-support",
        (DiscTrack(1, SectorAddress(0), SectorAddress(90)),),
        SectorAddress(90),
    )
    pcm = random.Random(97134 + packet_sectors).randbytes(90 * 2352)
    flags = tuple((8 * 588 + frame, 15) for frame in range(flagged_frames))
    faults = tuple(
        ReadFault(
            call=call,
            kind=FaultKind.C2_ERROR,
            c2_masks=flags,
            disc_relative=True,
        )
        for call in range(1, initial_originals + 1)
    ) + (ReadFault(call=initial_originals + 1, kind=FaultKind.READ_ERROR),)
    drive = VirtualDrive(layout, MemoryPcm(pcm), faults=faults)
    available = SampleRange(SampleFramePosition(0), SampleFramePosition(90 * 588))

    with drive.open(layout.media_id) as session:
        transport = TransformSession(session, lambda block, call: block)
        reader = SecureReader(
            transport,
            drive.info,
            available,
            SecureSettings(quality=RecoveryQuality.LOW, use_c2=True),
        )
        result = reader.read(
            SectorAddress(8), SectorCount(packet_sectors), CancellationToken()
        )

    assert result.pcm == pcm[8 * 2352 : (8 + packet_sectors) * 2352]
    assert reader.report.read_errors == 1
    assert not reader.report.unresolved_ranges
    assert reader.report.independent_reads == len(transport.requests) - 1
    parent_commands = initial_originals + 1
    assert [count for _, count in transport.requests[:parent_commands]] == [
        packet_sectors + 2
    ] * parent_commands
    smaller_commands = transport.requests[parent_commands:]
    assert smaller_commands
    # The actual command failure warrants one split. Merely comparing the same
    # three/four inherited originals cannot justify another split before the
    # children acquire the support needed to establish their sample positions.
    assert {count for _, count in smaller_commands} == {packet_sectors // 2 + 2}
    assert len(smaller_commands) <= 12
    assert len(transport.requests) <= parent_commands + 12
