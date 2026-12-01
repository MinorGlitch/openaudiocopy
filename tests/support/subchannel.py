"""A subchannel disc that answers position queries the way each gap method asks."""

import binascii
from collections.abc import Callable
from dataclasses import replace

from openaudiocopy.core.control import CancellationToken
from openaudiocopy.core.devices import DeviceError, DeviceErrorCode
from openaudiocopy.core.layout.settings import GapMethod
from openaudiocopy.core.layout.subchannel import QPosition, decode_position
from openaudiocopy.core.models.disc import DiscLayout, DiscTrack, TrackIndex, TrackKind
from openaudiocopy.core.models.units import SectorAddress, SectorCount


def bcd(value: int) -> int:
    return value // 10 * 16 + value % 10


def q_time(sectors: int) -> bytes:
    return bytes(
        bcd(part) for part in (sectors // 4500, sectors // 75 % 60, sectors % 75)
    )


def raw_packet(payload: bytes) -> bytes:
    assert len(payload) == 10
    packet = payload + (binascii.crc_hqx(payload, 0) ^ 0xFFFF).to_bytes(2, "big")
    # Non-Q channels deliberately contain ones, to catch accidentally reading P.
    return bytes(
        0xBF | (((value >> bit) & 1) << 6)
        for value in packet
        for bit in range(7, -1, -1)
    )


def position_q(
    address: int, track: int, index: int, relative: int, *, data: bool = False
) -> bytes:
    return raw_packet(
        bytes((0x41 if data else 1, bcd(track), bcd(index)))
        + q_time(relative)
        + b"\0"
        + q_time(address + 150)
    )


def catalog_q(address: int, *, isrc: bool = False) -> bytes:
    """A catalog-number or ISRC frame: no track, index or address.

    Its last byte continues the frame count of the absolute time.
    """
    frame = (address + 150) % 75
    return raw_packet(bytes((3 if isrc else 2,)) + bytes(8) + bytes((bcd(frame),)))


def track(
    number: int, start: int, end: int, *indices: tuple[int, int], data: bool = False
) -> DiscTrack:
    return DiscTrack(
        number=number,
        start=SectorAddress(start),
        end=SectorAddress(end),
        indices=tuple(TrackIndex(index, SectorAddress(at)) for index, at in indices),
        kind=TrackKind.DATA if data else TrackKind.AUDIO,
    )


def example() -> DiscLayout:
    return DiscLayout(
        "example",
        (
            track(1, 3, 100, (0, 0), (1, 3), (2, 25), (3, 60)),
            track(2, 100, 180, (0, 95), (1, 100), (2, 140)),
        ),
        SectorAddress(180),
    )


class QDisc:
    def __init__(self, truth: DiscLayout) -> None:
        self.truth = truth
        self.layout = replace(
            truth,
            tracks=tuple(
                replace(t, indices=(), pregap_known=False, indices_complete=False)
                for t in truth.tracks
            ),
        )
        self.requests: list[int] = []
        self.filter: Callable[[int, bytes], bytes] = lambda address, packet: packet

    def packet(self, address: int) -> bytes:
        candidates = [
            item
            for item in self.truth.tracks
            if item.pregap_start <= address < item.end
        ]
        chosen = candidates[-1]
        index = 0 if address < chosen.start else 1
        for item in chosen.indices:
            if item.position <= address:
                index = item.number
        relative = abs(address - chosen.start)
        return position_q(
            address, chosen.number, index, relative, data=chosen.kind == TrackKind.DATA
        )

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        cancel.check()
        assert count == 1
        self.requests.append(start)
        return self.filter(start, self.packet(start))


class MethodDisc(QDisc):
    subchannel_batch_size = 25

    def __init__(self, truth: DiscLayout | None = None) -> None:
        super().__init__(truth or example())
        self.supported = {GapMethod.A, GapMethod.B, GapMethod.C}
        self.calls: list[tuple[GapMethod, int, int]] = []
        self.reported_shift = 0
        self.raw_delay = 0

    def read_subchannel(
        self, start: SectorAddress, count: SectorCount, cancel: CancellationToken
    ) -> bytes:
        cancel.check()
        self.calls.append((GapMethod.A, start, start + count))
        if GapMethod.A not in self.supported:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "A unavailable")
        packets = []
        for requested in range(start, start + count):
            address = requested - self.raw_delay
            if address < 0 or address >= self.truth.lead_out:
                packets.append(bytes(96))
            else:
                packets.append(self.filter(requested, self.packet(address)))
        return b"".join(packets)

    def read_position_samples(
        self,
        start: SectorAddress,
        end: SectorAddress,
        cancel: CancellationToken,
        *,
        play: bool,
    ) -> tuple[QPosition, ...]:
        cancel.check()
        method = GapMethod.C if play else GapMethod.B
        self.calls.append((method, start, end))
        if method not in self.supported:
            raise DeviceError(DeviceErrorCode.UNSUPPORTED, "Method unavailable")
        samples = []
        for address in range(start, end if play else start + 1):
            position = decode_position(self.packet(address))
            assert position is not None
            samples.append(
                replace(position, absolute=SectorAddress(address + self.reported_shift))
            )
        return tuple(samples)
