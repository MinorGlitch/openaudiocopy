"""Decode on-disc position Q; no transport-specific BCD or address guesses."""

from dataclasses import dataclass

from openaudiocopy.core.models.disc import TrackKind
from openaudiocopy.core.models.units import SectorAddress


@dataclass(frozen=True, slots=True)
class QPosition:
    track: int
    index: int
    absolute: SectorAddress
    relative: int
    kind: TrackKind

    @property
    def ordinal(self) -> int:
        return self.track * 100 + self.index


def _bcd(value: int) -> int:
    high, low = value >> 4, value & 15
    if high > 9 or low > 9:
        raise ValueError("Invalid BCD in position Q")
    return high * 10 + low


def _time(data: bytes) -> int:
    minute, second, frame = (_bcd(value) for value in data)
    if second >= 60 or frame >= 75:
        raise ValueError("Invalid position Q time")
    return (minute * 60 + second) * 75 + frame


def decode_position(raw: bytes) -> QPosition | None:
    """Raw P-W is 96 interleaved symbols; Q occupies bit 6, MSB first.

    ADR 2/3 packets are ordinary catalog/ISRC data, not failed position reads.
    A CRC-valid ADR 1 packet is still evidence only for its embedded address.
    """
    if len(raw) != 96:
        raise ValueError("Subchannel sector must contain 96 raw P-W bytes")
    packet = bytes(
        sum(((raw[offset + bit] >> 6) & 1) << (7 - bit) for bit in range(8))
        for offset in range(0, 96, 8)
    )
    crc = 0
    for value in packet[:10]:
        crc ^= value << 8
        for _ in range(8):
            crc = ((crc << 1) ^ (0x1021 if crc & 0x8000 else 0)) & 0xFFFF
    if int.from_bytes(packet[10:], "big") != crc ^ 0xFFFF:
        raise ValueError("Position Q CRC does not match")
    if packet[0] & 15 != 1:
        return None
    if packet[6] != 0:
        raise ValueError("Position Q reserved byte is nonzero")

    track = 170 if packet[1] == 0xAA else _bcd(packet[1])
    if track == 0:
        raise ValueError("Lead-in Q is not a program position")
    return QPosition(
        track=track,
        index=_bcd(packet[2]),
        absolute=SectorAddress(_time(packet[7:10]) - 150),
        relative=_time(packet[3:6]),
        kind=TrackKind.DATA if packet[0] & 0x40 else TrackKind.AUDIO,
    )
