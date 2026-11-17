"""Virtual captures with useful audio far from each packet's requested position."""

import random
from dataclasses import dataclass

from openaudiocopy.core.models.disc import DiscLayout, DiscTrack
from openaudiocopy.core.models.units import (
    SampleFrameCount,
    SampleFramePosition,
    SampleRange,
    SectorAddress,
    SectorCount,
)
from openaudiocopy.devices.virtual import FaultKind, ReadFault, VirtualDrive

from .audio import AlbumPcm


@dataclass(frozen=True, slots=True)
class SupportedPacketScenario:
    drive: VirtualDrive
    command_start: SectorAddress
    command_count: SectorCount
    preceding: SampleRange
    wanted: SampleRange


def supported_packet_scenario() -> SupportedPacketScenario:
    """Use ordinary shifts and C2 flags; recovery remains outside the simulator.

    Nine originals agree at the requested position. Four have flagged payloads.
    Seven later commands return different earlier passages, but their complete
    packets contain the wanted audio farther inside. Their final half is flagged,
    leaving only five clean originals there even after successful positioning.
    """
    layout = DiscLayout(
        "supported-packet-demo",
        (DiscTrack(1, SectorAddress(0), SectorAddress(80)),),
        SectorAddress(80),
    )
    preceding = SampleRange(
        SampleFramePosition(32 * 588), SampleFramePosition(33 * 588)
    )
    wanted = SampleRange(SampleFramePosition(33 * 588), SampleFramePosition(34 * 588))
    faults = []
    for call in range(6, 10):
        faults.append(
            ReadFault(
                call=call,
                kind=FaultKind.C2_ERROR,
                c2_masks=tuple(
                    (frame, 15) for frame in range(wanted.start, wanted.end)
                ),
                disc_relative=True,
            )
        )
    for call in range(10, 17):
        faults.append(
            ReadFault(
                call=call,
                kind=FaultKind.SHIFT,
                shift_frames=-(call - 9) * 4 * 588,
                c2_masks=tuple(
                    (frame, 15) for frame in range(wanted.start + 294, wanted.end)
                ),
                disc_relative=True,
            )
        )
    return SupportedPacketScenario(
        drive=VirtualDrive(layout, AlbumPcm(layout), faults=tuple(faults)),
        command_start=SectorAddress(32),
        command_count=SectorCount(40),
        preceding=preceding,
        wanted=wanted,
    )


class RepeatedPassagePcm:
    """Generate repeated musical passages without allocating the virtual disc."""

    def __init__(
        self,
        layout: DiscLayout,
        packet_passage_start: int = 2500,
        reference_gap: int = 300,
    ) -> None:
        self._background = AlbumPcm(layout)
        passage = random.Random(523709).randbytes(256 * 4)
        changed = random.Random(190337).randbytes(8 * 4)
        self._patches = (
            (700, passage),
            (700 + reference_gap, passage),
            (820 + reference_gap, changed),
            *(
                (sector * 588 + packet_passage_start, passage)
                for sector in range(10, 41, 5)
            ),
        )

    def read(self, start: SampleFramePosition, count: SampleFrameCount) -> bytes:
        pcm = bytearray(self._background.read(start, count))
        for position, patch in self._patches:
            first = max(start, position)
            last = min(start + count, position + len(patch) // 4)
            if first < last:
                pcm[(first - start) * 4 : (last - start) * 4] = patch[
                    (first - position) * 4 : (last - position) * 4
                ]
        return bytes(pcm)


def repeated_packet_scenario(
    *, packet_passage_start: int = 2500, reference_gap: int = 300
) -> SupportedPacketScenario:
    """A unique packet passage must not choose between repeated output regions."""
    layout = DiscLayout(
        "repeated-packet-demo",
        (DiscTrack(1, SectorAddress(0), SectorAddress(50)),),
        SectorAddress(50),
    )
    faults = [
        ReadFault(
            call=call,
            kind=FaultKind.C2_ERROR,
            c2_masks=tuple(
                (frame, 15)
                for first in (820, 820 + reference_gap)
                for frame in range(first, first + 8)
            ),
            disc_relative=True,
        )
        for call in range(6, 10)
    ]
    faults.extend(
        ReadFault(
            call=call,
            kind=FaultKind.SHIFT,
            shift_frames=(10 + (call - 10) * 5) * 588,
        )
        for call in range(10, 17)
    )
    return SupportedPacketScenario(
        drive=VirtualDrive(
            layout,
            RepeatedPassagePcm(layout, packet_passage_start, reference_gap),
            faults=tuple(faults),
        ),
        command_start=SectorAddress(0),
        command_count=SectorCount(5),
        preceding=SampleRange(SampleFramePosition(0), SampleFramePosition(588)),
        wanted=SampleRange(SampleFramePosition(588), SampleFramePosition(2940)),
    )


def displaced_overlap_scenario(shift_frames: int) -> SupportedPacketScenario:
    """Six displaced reads share audio with ten subsequent positioned reads.

    The first two commands establish the preceding sector. The next six return
    displaced audio; the remaining ten reads fill the ordinary Low retry budget.
    """
    layout = DiscLayout(
        "displaced-overlap-demo",
        (DiscTrack(1, SectorAddress(0), SectorAddress(80)),),
        SectorAddress(80),
    )
    return SupportedPacketScenario(
        drive=VirtualDrive(
            layout,
            AlbumPcm(layout),
            faults=tuple(
                ReadFault(call=call, kind=FaultKind.SHIFT, shift_frames=shift_frames)
                for call in range(3, 9)
            ),
        ),
        command_start=SectorAddress(33),
        command_count=SectorCount(6),
        preceding=SampleRange(
            SampleFramePosition(32 * 588), SampleFramePosition(33 * 588)
        ),
        wanted=SampleRange(
            SampleFramePosition(33 * 588), SampleFramePosition(39 * 588)
        ),
    )
