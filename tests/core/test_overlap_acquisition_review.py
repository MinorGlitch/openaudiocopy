"""Damage in the sectors a command repeats sends its block to rereading."""

import random
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import ReadBlock, ReadSession
from openaudiocopy.core.extraction.secure.reader import SecureReader
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.recovery import (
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
from openaudiocopy.devices.virtual import MemoryPcm, VirtualDrive

PCM = random.Random(572).randbytes(24 * 2352)
LAYOUT = DiscLayout(
    "overlap-current-originals",
    (DiscTrack(1, SectorAddress(0), SectorAddress(24)),),
    SectorAddress(24),
)
PREVIOUS_FRAME = 10 * 588 + 200
CURRENT_FRAME = 11 * 588 + 100


class TwoBlockFault:
    def __init__(self, session: ReadSession) -> None:
        self.session, self.layout = session, session.layout
        self.originals: list[ReadBlock] = []

    def read(
        self,
        start: SectorAddress,
        count: SectorCount,
        cancel: CancellationToken,
        *,
        bypass_cache: bool = False,
        c2: bool = False,
    ) -> ReadBlock:
        block = self.session.read(
            start, count, cancel, bypass_cache=bypass_cache, c2=c2
        )
        call = len(self.originals) + 1
        data = bytearray(block.pcm)
        if 3 <= call <= 5:
            damaged = [CURRENT_FRAME]
            if call == 4:
                damaged.append(PREVIOUS_FRAME)
            for frame in damaged:
                offset = (frame - start * 588) * 4
                if 0 <= offset < len(data):
                    data[offset] ^= 0x55
        block = replace(block, pcm=bytes(data))
        self.originals.append(block)
        return block


def test_repeatable_damage_is_reread_when_the_repeated_sector_differs() -> None:
    drive = VirtualDrive(LAYOUT, MemoryPcm(PCM))
    with drive.open(LAYOUT.media_id) as native:
        session = TwoBlockFault(native)
        reader = SecureReader(
            session,
            drive.info,
            SampleRange(SampleFramePosition(0), SampleFramePosition(24 * 588)),
            SecureSettings(quality=RecoveryQuality.MEDIUM),
            block_sectors=SectorCount(1),
        )
        previous = reader.read(SectorAddress(10), SectorCount(1), CancellationToken())
        current = reader.read(SectorAddress(11), SectorCount(1), CancellationToken())

    assert previous.pcm == PCM[10 * 2352 : 11 * 2352]
    assert current.pcm == PCM[11 * 2352 : 12 * 2352]
    # Sector 10 takes two commands. Both ordinary reads of sector 11 return the
    # same wrong frame and differ only in repeated sector 10, so one round of
    # sixteen follows; fifteen of its reads are undamaged.
    assert [len(block.pcm) // 2352 for block in session.originals] == [1, 1] + [2] * 18
    assert reader.report.read_commands == 20
    assert reader.report.status == RecoveryStatus.RECOVERED
    assert reader.report.reread_ranges == (
        SampleRange(SampleFramePosition(11 * 588), SampleFramePosition(12 * 588)),
    )
    assert not reader.report.suspicious_ranges
